"""BOM completeness, orderables, footprints and land patterns, pin maps and
per-pin datasheet rules."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from atopile.prelayout.context import PASSIVE_KINDS, Ctx
from atopile.prelayout.footprint import (
    compare_land,
    electrical_pad_numbers,
    read_pads,
)
from atopile.prelayout.report import Severity as S

_PLACEHOLDER = re.compile(r"^(|TBD|TODO|XXX+|\?+|N/?A|GENERIC|PLACEHOLDER|DNP)$", re.I)
_BAD_LIFECYCLE = {
    "nrnd": S.WARNING,
    "last_time_buy": S.ERROR,
    "eol": S.ERROR,
    "obsolete": S.ERROR,
}


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def check_bom(ctx: Ctx) -> None:
    unprofiled_passives = 0
    for addr, part in sorted(ctx.design.parts.items()):
        if _PLACEHOLDER.match(part.mpn or "") or _PLACEHOLDER.match(
            part.manufacturer or ""
        ):
            ctx.emit(
                "bom.mpn_missing",
                S.ERROR,
                f"manufacturer/MPN is {part.manufacturer!r}/{part.mpn!r}",
                part=addr,
            )
            continue
        prof = ctx.profile_of.get(addr)
        if addr in ctx.family_only:
            ctx.emit(
                "bom.not_orderable",
                S.ERROR,
                f"{part.mpn} is not an orderable of {prof.name} "
                f"(datasheet orderables: {', '.join(prof.raw['orderables'])}); checked "
                "against that family's profile",
                part=addr,
                cite=prof.cite("orderable addendum"),
            )
            continue
        if prof is None:
            fam = ctx.profiles.find_family(part.mpn)
            if fam is not None and fam.raw.get("orderables"):
                ctx.emit(
                    "bom.not_orderable",
                    S.ERROR,
                    f"{part.mpn} is not an orderable of {fam.name} "
                    f"(datasheet orderables: {', '.join(fam.raw['orderables'])})",
                    part=addr,
                    cite=fam.cite("orderable addendum"),
                )
            elif part.kind in PASSIVE_KINDS:
                unprofiled_passives += 1
            else:
                ctx.emit(
                    "bom.no_profile",
                    S.WARNING,
                    f"{part.mpn} has no part profile: pinout, land and ratings are "
                    "unchecked against its datasheet",
                    part=addr,
                    hint="write parts/profiles/<mpn>.yaml from the datasheet",
                )
            continue
        orderables = prof.raw.get("orderables")
        if orderables and part.mpn.upper() not in (o.upper() for o in orderables):
            ctx.emit(
                "bom.not_orderable",
                S.ERROR,
                f"{part.mpn} is not an orderable of {prof.name} "
                f"(datasheet orderables: {', '.join(orderables)})",
                part=addr,
                cite=prof.cite("orderable addendum"),
            )
        life = str(prof.raw.get("lifecycle", "")).lower()
        if life in _BAD_LIFECYCLE:
            ctx.emit(
                "bom.lifecycle",
                _BAD_LIFECYCLE[life],
                f"{part.mpn} lifecycle is {life}",
                part=addr,
                cite=prof.cite(),
            )
        mfr = prof.raw.get("manufacturer")
        if (
            mfr
            and _norm(mfr) not in _norm(part.manufacturer)
            and _norm(part.manufacturer) not in _norm(mfr)
        ):
            ctx.emit(
                "bom.manufacturer",
                S.WARNING,
                f"manufacturer {part.manufacturer!r}, profile says {mfr!r}",
                part=addr,
            )
    ctx.report.stats["passives_without_profile"] = unprofiled_passives


def check_footprints(ctx: Ctx) -> None:
    cache: dict[Path, list] = {}
    for addr, part in sorted(ctx.design.parts.items()):
        fp = part.footprint_path
        if fp is None:
            ctx.emit("footprint.missing", S.ERROR, "no footprint given", part=addr)
            continue
        if not fp.exists():
            ctx.emit(
                "footprint.missing",
                S.ERROR,
                f"footprint file {part.footprint} not found (looked in {fp.parent})",
                part=addr,
                hint="layout and KiCad export will fail on this part",
            )
            continue
        if fp not in cache:
            try:
                cache[fp] = read_pads(fp)
            except OSError as e:
                ctx.emit("footprint.unreadable", S.ERROR, str(e), part=addr)
                continue
        pads = cache[fp]
        pad_nums = electrical_pad_numbers(pads)
        for num, pin in sorted(part.pins.items()):
            if num not in pad_nums:
                ctx.emit(
                    "footprint.pin_without_pad",
                    S.ERROR,
                    f"pin {num} ({'/'.join(pin.names) or '-'}) has no pad in "
                    f"{fp.name} (pads: {', '.join(sorted(pad_nums, key=_natkey))})",
                    part=addr,
                    pin=num,
                )
        undeclared = sorted(pad_nums - set(part.pins), key=_natkey)
        prof = ctx.profile_of.get(addr)
        if prof is not None:
            pkg = prof.raw.get("package") or {}
            expected = {str(p) for p in pkg.get("pads", [])}
            if expected and expected != pad_nums:
                extra = sorted(pad_nums - expected, key=_natkey)
                miss = sorted(expected - pad_nums, key=_natkey)
                ctx.emit(
                    "footprint.pads_vs_package",
                    S.ERROR,
                    f"{fp.name} pads differ from the {pkg.get('case', 'datasheet')} "
                    f"package: extra {extra or '-'}, missing {miss or '-'}",
                    part=addr,
                    cite=prof.cite(pkg.get("cite")),
                )
            land = pkg.get("land")
            if land and land.get("pads"):
                res = compare_land(
                    pads,
                    {str(k): tuple(v) for k, v in land["pads"].items()},
                    tuple(land["pad_size"]) if land.get("pad_size") else None,
                    float(land.get("tol_mm", 0.05)),
                )
                if not res.ok:
                    ctx.emit(
                        "footprint.land",
                        S.ERROR,
                        f"{fp.name}: {res.detail}",
                        part=addr,
                        cite=prof.cite(land.get("cite")),
                    )
            if undeclared:
                nc_ok = {n for n, s in prof.pins.items() if s.role == "nc"}
                undeclared = [n for n in undeclared if n not in nc_ok]
        if undeclared:
            connector = part.kind in ("J", "P", "CN", "X", "XS")
            shown = ", ".join(undeclared[:12]) + (
                f" (+{len(undeclared) - 12} more)" if len(undeclared) > 12 else ""
            )
            ctx.emit(
                "footprint.pad_without_pin",
                S.INFO if connector else S.WARNING,
                f"{len(undeclared)} pads of {fp.name} are not declared by "
                f"{part.component.split('::')[-1] or 'the component'}: {shown}",
                part=addr,
                hint=None
                if connector
                else "declare them (or `role: nc` in the profile) so they are not "
                "silently left unconnected",
            )


def _natkey(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _diff_norm(s: str) -> str:
    """Normalise a pin name, writing a complement marker (X*, X#, XB, X-) as XN."""
    s = re.sub(r"[*#]$|(?<=[A-Za-z0-9])-$", "N", s.strip())
    return _norm(s)


def _names_agree(declared: list[str], datasheet: str) -> bool:
    if not declared or not datasheet:
        return True
    # Repeated pins are numbered (IN_2, GND_7): compare the function name.
    alternates = [a for a in re.sub(r"_\d+$", "", datasheet).split("/") if a]
    for alt in alternates:
        d = _diff_norm(alt)
        for n in declared:
            m = _diff_norm(n)
            if not m or m == d or m.startswith(d) or d.startswith(m):
                return True
            # Abbreviations keep the end of the name: OUT0P for CLKout0,
            # BYP1 for LDObyp1, LD1 for Status_LD1. A true diff leg may add P.
            short, long_ = sorted(
                (m.removesuffix("P") if not d.endswith(("P", "N")) else m, d), key=len
            )
            if len(short) >= 3 and long_.endswith(short):
                return True
    return False


def check_pinmap(ctx: Ctx) -> None:
    for addr, part in sorted(ctx.design.parts.items()):
        prof = ctx.profile_of.get(addr)
        if prof is None or not prof.pins:
            continue
        for num, pin in sorted(part.pins.items(), key=lambda t: _natkey(t[0])):
            spec = prof.pins.get(num)
            pads = (prof.raw.get("package") or {}).get("pads")
            if spec is None and pads and str(num) in {str(x) for x in pads}:
                continue  # a real pad the (partial) profile doesn't describe
            if spec is None:
                ctx.emit(
                    "pinmap.unknown_pin",
                    S.ERROR,
                    f"pin {num} is not a pin of {prof.name}",
                    part=addr,
                    pin=num,
                    cite=prof.cite(),
                )
                continue
            aliases = [spec.name] + list(
                (prof.raw.get("pins", {}).get(num) or {}).get("aliases", [])
                if isinstance(prof.raw.get("pins", {}).get(num), dict)
                else []
            )
            if not any(_names_agree(pin.names, a) for a in aliases):
                ctx.emit(
                    "pinmap.name_mismatch",
                    S.ERROR,
                    f"component calls pin {num} {'/'.join(pin.names)!r}; the datasheet "
                    f"pin {num} is {spec.name} ({spec.role or 'no role'})",
                    part=addr,
                    pin=num,
                    net=pin.net,
                    cite=prof.cite(spec.cite or "pin configuration"),
                    hint="the symbol/component pin map disagrees with the datasheet",
                )


def _floating_severity(role: str) -> S | None:
    if role in ("nc",):
        return None
    if role in (
        "gnd",
        "power_in",
        "required",
        "enable",
        "feedback",
        "rf_in",
        "rf_out",
    ):
        return S.ERROR
    return S.WARNING


def check_pin_roles(ctx: Ctx) -> None:
    for addr, part in sorted(ctx.design.parts.items()):
        prof = ctx.profile_of.get(addr)
        for num, pin in sorted(part.pins.items(), key=lambda t: _natkey(t[0])):
            spec = prof.pins.get(num) if prof else None
            role = spec.role if spec else ""
            cite = prof.cite(spec.cite or "pin functions") if (prof and spec) else None
            label = f"{spec.name if spec else '/'.join(pin.names)}"
            floating = ctx.is_floating(pin)
            if role == "nc" or (not role and ctx.looks_nc(pin)):
                if not floating:
                    ctx.emit(
                        "pin.must_be_nc",
                        S.ERROR if role == "nc" else S.WARNING,
                        f"{label} must be left unconnected but is on {pin.net}",
                        part=addr,
                        pin=num,
                        net=pin.net,
                        cite=cite,
                    )
                continue
            if role == "gnd":
                if not ctx.is_ground(pin.net):
                    ctx.emit(
                        "pin.gnd_not_grounded",
                        S.ERROR,
                        f"{label} is a ground pin but is "
                        + (
                            f"on {pin.net}"
                            if pin.net and not floating
                            else "unconnected"
                        ),
                        part=addr,
                        pin=num,
                        net=pin.net,
                        cite=cite,
                    )
                continue
            if (
                role
                in ("power_in", "enable", "feedback", "rf_in", "rf_out", "required")
                and ctx.is_ground(pin.net)
                and role != "required"
            ):
                if role == "enable":
                    msg = (
                        f"{label} (enable) is tied to ground: the device never turns on"
                    )
                else:
                    msg = f"{label} ({role}) is tied to ground"
                ctx.emit(
                    "pin.role_grounded",
                    S.ERROR,
                    msg,
                    part=addr,
                    pin=num,
                    net=pin.net,
                    cite=cite,
                )
                continue
            if floating:
                if spec and spec.float_ok:
                    continue  # the datasheet allows leaving it open
                sev = _floating_severity(role) if role else S.WARNING
                if sev is None:
                    continue
                ctx.emit(
                    "pin.floating",
                    sev,
                    f"{label}{f' ({role})' if role else ''} "
                    "is not connected to anything",
                    part=addr,
                    pin=num,
                    net=pin.net,
                    cite=cite,
                )


def _target_net(ctx: Ctx, part, target: str) -> tuple[str | None, bool]:
    """Resolve a rule target: 'gnd' -> (None, True) meaning any ground; a pin
    name -> that pin's net; a glob -> first matching net name."""
    if target.lower() in ("gnd", "ground"):
        return None, True
    net = ctx.net_of_named(part, target)
    if net:
        return net, False
    for n in ctx.design.nets:
        if fnmatch.fnmatch(n, target):
            return n, False
    return None, False


def check_pin_rules(ctx: Ctx) -> None:
    for addr, part in sorted(ctx.design.parts.items()):
        prof = ctx.profile_of.get(addr)
        if prof is None:
            continue
        for rule in prof.raw.get("rules") or []:
            try:
                _apply_rule(ctx, part, prof, rule)
            except Exception as e:  # noqa: BLE001 - a bad rule is a profile bug
                ctx.emit(
                    "profile.bad_rule",
                    S.WARNING,
                    f"rule {rule!r} in {prof.path.name} could not be applied: {e}",
                    part=addr,
                )


def _apply_rule(ctx: Ctx, part, prof, rule: dict) -> None:
    pin_name = str(rule["pin"])
    pins = ctx.pins_by_profile_name(part, pin_name)
    if not pins:
        return
    net = pins[0].net
    cite = prof.cite(rule.get("cite"))
    sev = S(rule.get("severity", "error"))
    addr = part.address
    note = rule.get("why", "")
    suffix = f" ({note})" if note else ""

    def emit(check, msg, hint=None):
        ctx.emit(
            check,
            sev,
            msg + suffix,
            part=addr,
            pin=pins[0].number,
            net=net,
            cite=cite,
            hint=hint or rule.get("fix"),
        )

    if "same_net" in rule:
        other, _ = _target_net(ctx, part, str(rule["same_net"]))
        if net is None or net != other:
            emit(
                "rule.same_net",
                f"{pin_name} must be tied to "
                f"{rule['same_net']} ({other}) but is on {net}",
            )
    if "not_net" in rule:
        tgt = str(rule["not_net"])
        other, gnd = _target_net(ctx, part, tgt)
        if (gnd and ctx.is_ground(net)) or (other and net == other):
            emit(
                "rule.not_net", f"{pin_name} must not be tied to {tgt} but is on {net}"
            )
    if "resistor_to" in rule:
        tgt = str(rule["resistor_to"])
        other, gnd = _target_net(ctx, part, tgt)
        found = ctx.resistors_between(net, None if gnd else other) if net else []
        lo, hi = rule.get("ohms") or (0.0, float("inf"))
        ok = [r for r in found if (v := _ohms(r)) is None or lo <= v <= hi]
        if not ok:
            if net is None or ctx.net_size(net) <= 1:
                state = "it is unconnected"
            elif ctx.is_ground(net):
                state = f"it is tied directly to ground ({net})"
            elif found:
                state = "the resistor found is out of range: " + ", ".join(
                    f"{r.address} ({_ohms(r)} ohm)" for r in found
                )
            else:
                state = f"none found on {net}"
            emit(
                "rule.resistor_to",
                f"{pin_name} needs a resistor to {tgt}"
                + (f" of {lo:g}-{hi:g} ohm" if rule.get("ohms") else "")
                + f"; {state}",
            )
    if "divider" in rule:
        top, bottom = rule["divider"].get("top"), rule["divider"].get("bottom", "GND")
        top_net, _ = _target_net(ctx, part, str(top))
        to_top = ctx.resistor_path_ohms(net, top_net) if (net and top_net) else None
        if bottom.lower() in ("gnd", "ground"):
            to_bot = bool(ctx.resistors_between(net, None)) if net else False
        else:
            bn, _ = _target_net(ctx, part, str(bottom))
            to_bot = (
                ctx.resistor_path_ohms(net, bn) is not None if (net and bn) else False
            )
        if to_top is None or not to_bot:
            missing = [
                s
                for s, ok in (
                    ("top (to " + str(top) + ")", to_top is not None),
                    ("bottom (to " + str(bottom) + ")", to_bot),
                )
                if not ok
            ]
            emit(
                "rule.divider",
                f"{pin_name} must sit on a resistor divider from {top} to {bottom}; "
                f"missing the {' and '.join(missing)} resistor",
            )
    if rule.get("series_cap"):
        caps = (
            [
                p
                for p, other in ctx.design.two_terminal_bridges(net, "C")
                if not ctx.is_ground(other)
            ]
            if net
            else []
        )
        if not caps:
            emit(
                "rule.series_cap", f"{pin_name} needs a series (AC-coupling) capacitor"
            )
    if rule.get("pull_up"):
        ups = (
            [
                p
                for p, other in ctx.design.two_terminal_bridges(net, "R")
                if not ctx.is_ground(other)
            ]
            if net
            else []
        )
        if not ups:
            emit("rule.pull_up", f"{pin_name} needs a pull-up resistor")


def _ohms(part):
    from atopile.prelayout.context import parse_ohms

    return parse_ohms(part)
