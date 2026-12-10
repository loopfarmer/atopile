"""RF cascade sanity: filter passbands against the band, alias rejection,
and a Friis cascade where the profiles carry gain and noise figure.

Profile `rf:` block (all numbers from the datasheet, with a cite):

    rf:
      type: lowpass | bandpass | highpass | amp | balun | coupler | attenuator
      passband_mhz: [0, 550]          # guaranteed passband (spec-table limit)
      il_db: 1.0                      # max insertion loss in the passband
      fc_3db_mhz: 605                 # informational
      rejection_db: [[800, 20], [1050, 35]]   # guaranteed minimums from these freqs up
      gain_db: 14  nf_db: 1.0  p1db_dbm: 20
      range_mhz: [10, 3000]           # rated range (baluns, couplers, amps)
      cite: "spec table"
"""

from __future__ import annotations

import math

from atopile.prelayout.context import Ctx
from atopile.prelayout.report import Severity as S


def _rejection_at(rf: dict, f: float) -> float:
    """Guaranteed rejection at f, from the step table (0 if not covered)."""
    best = 0.0
    for fm, db in rf.get("rejection_db") or []:
        if f >= fm:
            best = float(db)
    if (
        rf.get("type") == "lowpass"
        and rf.get("passband_mhz")
        and f <= rf["passband_mhz"][1]
    ):
        return 0.0
    return best


def alias_bands(
    band: tuple[float, float], fs: float, max_mhz: float
) -> list[tuple[float, float]]:
    """Bands that fold onto the same baseband as `band` at sample rate fs."""
    lo, hi = band
    out = []
    k = 0
    while k * fs / 2 < max_mhz:
        z_lo, z_hi = k * fs / 2, (k + 1) * fs / 2
        # Image of the band in zone k.
        bb_lo, bb_hi = _fold(lo, fs), _fold(hi, fs)
        a, b = sorted((bb_lo, bb_hi))
        if k % 2 == 0:
            img = (z_lo + a, z_lo + b)
        else:
            img = (z_hi - b, z_hi - a)
        if not (img[1] > lo and img[0] < hi):  # not the band itself
            out.append((max(img[0], 0.0), min(img[1], max_mhz)))
        k += 1
    return [b for b in out if b[1] > b[0]]


def _fold(f: float, fs: float) -> float:
    r = f % fs
    return r if r <= fs / 2 else fs - r


def run(ctx: Ctx) -> None:
    rf_cfg = ctx.constraints.get("rf") or {}
    band = rf_cfg.get("band_mhz")
    rf_parts = {a: p.raw["rf"] for a, p in ctx.profile_of.items() if p.raw.get("rf")}
    if not band:
        if rf_parts:
            ctx.report.checks_skipped["rf"] = "no rf.band_mhz in prelayout.yaml"
        return
    lo, hi = map(float, band)
    for addr, rf in sorted(rf_parts.items()):
        prof = ctx.profile_of[addr]
        cite = prof.cite(rf.get("cite"))
        rng = rf.get("passband_mhz") or rf.get("range_mhz")
        if rng and not (rng[0] <= lo and hi <= rng[1]):
            what = "passband" if rf.get("passband_mhz") else "rated range"
            extra = ""
            if rf.get("fc_3db_mhz") and float(rf["fc_3db_mhz"]) < hi + 0.1 * (hi - lo):
                extra = f"; 3 dB corner {rf['fc_3db_mhz']} MHz is at the band edge"
            ctx.emit(
                "rf.band_coverage",
                S.ERROR,
                f"{prof.name} {what} {rng[0]:g}-{rng[1]:g} MHz does not cover the "
                f"{lo:g}-{hi:g} MHz band{extra}",
                part=addr,
                cite=cite,
            )
    fs = rf_cfg.get("sample_rate_mhz")
    for chain in rf_cfg.get("chains") or []:
        stages = [s for s in chain.get("stages", [])]
        missing = [s for s in stages if s not in ctx.design.parts]
        if missing:
            ctx.emit(
                "rf.chain_unknown_stage",
                S.ERROR,
                f"chain {chain.get('name')}: no part {missing}",
            )
            continue
        need = chain.get("alias_rejection_db")
        if fs and need is not None:
            if chain.get("alias_bands_mhz"):
                bands = [tuple(map(float, b)) for b in chain["alias_bands_mhz"]]
                basis = "alias bands given in prelayout.yaml"
            else:
                bands = alias_bands(
                    (lo, hi), float(fs), float(chain.get("alias_max_mhz", 2 * fs))
                )
                basis = f"images that fold onto the band at {fs:g} MSPS"
            filters = [
                ctx.profile_of[s].name
                for s in stages
                if rf_parts.get(s, {}).get("type")
                in ("lowpass", "bandpass", "highpass")
            ]
            for a, b in bands:
                worst = None
                for f in (a, (a + b) / 2, b):
                    rej = sum(
                        _rejection_at(rf_parts[s], f) for s in stages if s in rf_parts
                    )
                    if worst is None or rej < worst[1]:
                        worst = (f, rej)
                if worst is not None and worst[1] < float(need):
                    ctx.emit(
                        "rf.alias_rejection",
                        S.ERROR,
                        f"chain {chain.get('name')}: "
                        f"{a:.0f}-{b:.0f} MHz ({basis}) gets "
                        f"{worst[1]:.0f} dB guaranteed "
                        f"rejection at {worst[0]:.0f} MHz from "
                        f"{', '.join(filters) or 'no filter'}; {need} dB required",
                        cite=(
                            "the filters' guaranteed stopband "
                            "figures (typical curves not credited)"
                        ),
                    )
        # Friis cascade, when every stage has numbers.
        g_lin, f_tot, ok, gain_db = 1.0, 1.0, True, 0.0
        for s in stages:
            rf = rf_parts.get(s)
            if rf is None:
                ok = False
                break
            g = rf.get("gain_db")
            if g is None and rf.get("il_db") is not None:
                g = -float(rf["il_db"])
            nf = rf.get("nf_db", -g if g is not None and g < 0 else None)
            if g is None or nf is None:
                ok = False
                break
            f_tot += (10 ** (nf / 10) - 1) / g_lin
            g_lin *= 10 ** (g / 10)
            gain_db += g
        if ok and stages:
            ctx.emit(
                "rf.cascade",
                S.INFO,
                f"chain {chain.get('name')}: gain {gain_db:.1f} dB, NF "
                f"{10 * math.log10(f_tot):.2f} dB (datasheet "
                "worst-case IL, typical gain/NF)",
            )
        elif stages:
            ctx.emit(
                "rf.cascade_incomplete",
                S.INFO,
                f"chain {chain.get('name')}: a stage has no gain/NF in its profile; "
                "cascade not computed",
            )
