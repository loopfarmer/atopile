"""Signal nets: driver contention, logic-level compatibility, schematic symbols.

Driver contention needs only pin roles. Logic levels need a `logic:` block in
the profile (top level, or per pin to override it):

    logic:
      supply: IOVDD          # pin whose rail sets the levels (or supply_v: 1.8)
      vih_frac: 0.7          # or vih_v: 1.26  (same for vil, voh, vol)
      vil_frac: 0.3
      voh_frac: 0.8          # or voh_drop_v: 0.4 for "VCC - 0.4 V"
      vol_v: 0.4
      max_over_supply_v: 0.3 # absolute maximum on an input: supply + 0.3 V
                             # (or abs_max_v; a pin's `voltage: {max: ...}` wins)

Nets that leave the board (a connector to an FPGA bank) have no profile on
the far side; declare the receiver in prelayout.yaml instead:

    logic_domains:
      - {name: "FPGA VADJ bank", parts: ["fmc"], pin_names: ["lmk_*", "spi_*"],
         nets: ["FMC_LA*"], supply_v: 1.8,
         vih_v: 1.17, vil_v: 0.63, abs_max_v: 2.0, cite: "DS925 HP I/O"}

Symbol checks compare the component's `.kicad_sym` pins with its declared
pins: a pin the symbol lacks never reaches the schematic.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path

from atopile.prelayout.checks.parts import _names_agree, _natkey
from atopile.prelayout.checks.power import voltage_from_name
from atopile.prelayout.constraints import net_matches
from atopile.prelayout.context import Ctx
from atopile.prelayout.model import Part, Pin
from atopile.prelayout.profiles import PinSpec, Profile
from atopile.prelayout.report import Severity as S

_PUSH_PULL = ("output", "power_out", "switch")
_SOURCES = ("output", "bidir", "open_drain")
_SINKS = ("input", "bidir")


@dataclass
class Levels:
    supply_v: float | None = None
    vih: float | None = None
    vil: float | None = None
    voh: float | None = None
    vol: float | None = None
    vmax: float | None = None
    src: str = ""


@dataclass
class Term:
    part: Part
    pin: Pin
    spec: PinSpec | None
    prof: Profile | None

    @property
    def role(self) -> str:
        return self.spec.role if self.spec else ""

    @property
    def label(self) -> str:
        name = (
            self.spec.name if self.spec and self.spec.name else "/".join(self.pin.names)
        )
        return f"{self.part.address}.{name or self.pin.number}"


def rail_v(ctx: Ctx, net: str | None) -> float | None:
    if not net:
        return None
    if ctx.is_ground(net):
        return 0.0
    v = (ctx.rails.get(net) or {}).get("voltage")
    if v is not None:
        return float(v)
    decl = ctx.constraints.rail(net) or {}
    if "voltage" in decl:
        return float(decl["voltage"])
    v = voltage_from_name(net)
    if v is None and net in ctx.design.nets:
        for alias in ctx.design.nets[net].aliases:
            v = v or voltage_from_name(alias)
    return v


def levels(ctx: Ctx, t: Term) -> Levels | None:
    if t.prof is None or t.spec is None:
        return None
    cfg = {**(t.prof.raw.get("logic") or {}), **(t.spec.logic or {})}
    if not cfg:
        return None
    lv = Levels(src=t.prof.cite("logic levels"))
    if cfg.get("supply_v") is not None:
        lv.supply_v = float(cfg["supply_v"])
    elif cfg.get("supply"):
        lv.supply_v = rail_v(ctx, ctx.net_of_named(t.part, str(cfg["supply"])))
    for k in ("vih", "vil", "voh", "vol"):
        if cfg.get(f"{k}_v") is not None:
            setattr(lv, k, float(cfg[f"{k}_v"]))
        elif cfg.get(f"{k}_frac") is not None and lv.supply_v is not None:
            setattr(lv, k, float(cfg[f"{k}_frac"]) * lv.supply_v)
    if cfg.get("voh_drop_v") is not None and lv.supply_v is not None and lv.voh is None:
        lv.voh = lv.supply_v - float(cfg["voh_drop_v"])  # e.g. VCC - 0.4 V
    if t.spec.voltage and t.spec.voltage.get("max") is not None:
        lv.vmax = float(t.spec.voltage["max"])
    elif cfg.get("abs_max_v") is not None:
        lv.vmax = float(cfg["abs_max_v"])
    elif cfg.get("max_over_supply_v") is not None and lv.supply_v is not None:
        lv.vmax = lv.supply_v + float(cfg["max_over_supply_v"])
    return lv


def _terms(ctx: Ctx, net: str) -> list[Term]:
    out = []
    for addr, num in ctx.design.nets[net].pins:
        part = ctx.design.parts[addr]
        prof = ctx.profile_of.get(addr)
        out.append(
            Term(part, part.pins[num], prof.pins.get(num) if prof else None, prof)
        )
    return out


def check_contention(ctx: Ctx) -> None:
    for net in sorted(ctx.design.nets):
        terms = _terms(ctx, net)
        drivers: dict[str, list[Term]] = {}
        for t in terms:
            if t.role in _PUSH_PULL and not (t.spec and t.spec.tristate):
                drivers.setdefault(t.part.address, []).append(t)
        if not drivers:
            continue
        if ctx.is_ground(net):
            for ts in drivers.values():
                t = ts[0]
                if t.role == "output":
                    ctx.emit(
                        "net.output_grounded",
                        S.ERROR,
                        f"{t.label} is a push-pull output tied to ground",
                        part=t.part.address,
                        pin=t.pin.number,
                        net=net,
                        cite=t.prof.cite(t.spec.cite or "pin functions")
                        if t.prof and t.spec
                        else None,
                    )
            continue
        if len(drivers) > 1:
            who = ", ".join(f"{ts[0].label} ({ts[0].role})" for ts in drivers.values())
            ctx.emit(
                "net.contention",
                S.ERROR,
                f"{len(drivers)} parts drive this net: {who}. Only one push-pull "
                "driver per net (mark bus pins `tristate: true` in the profile)",
                net=net,
            )
        od = [t for t in terms if t.role == "open_drain"]
        pp = [ts[0] for ts in drivers.values() if ts[0].role == "output"]
        if od and pp:
            ctx.emit(
                "net.open_drain_vs_push_pull",
                S.WARNING,
                f"open-drain {od[0].label} shares the net with push-pull "
                f"{pp[0].label}: when it pulls low it fights the driver",
                net=net,
            )


def _pullup_v(ctx: Ctx, net: str) -> tuple[float | None, str]:
    for part, other in ctx.design.two_terminal_bridges(net, "R"):
        v = rail_v(ctx, other)
        if v:
            return v, f"pull-up {part.address} to {other}"
    return None, ""


def _domain_levels(dom: dict) -> Levels:
    vs = dom.get("supply_v")
    lv = Levels(supply_v=float(vs) if vs is not None else None)
    lv.src = dom.get("cite") or f"logic_domains: {dom.get('name', '')}"
    for k in ("vih", "vil"):
        if dom.get(f"{k}_v") is not None:
            setattr(lv, k, float(dom[f"{k}_v"]))
        elif dom.get(f"{k}_frac") is not None and lv.supply_v is not None:
            setattr(lv, k, float(dom[f"{k}_frac"]) * lv.supply_v)
    if dom.get("abs_max_v") is not None:
        lv.vmax = float(dom["abs_max_v"])
    elif dom.get("max_over_supply_v") is not None and lv.supply_v is not None:
        lv.vmax = lv.supply_v + float(dom["max_over_supply_v"])
    return lv


class _Domain:
    """Stands in for the receiver on the far side of a connector."""

    def __init__(self, dom: dict):
        self.label = dom.get("name") or "logic domain"
        self.address = f"<{self.label}>"


def _in_domain(net: str, aliases: list[str], terms: list[Term], dom: dict) -> bool:
    """A net is in a domain by name, or by touching a connector's pins:
    `parts` (address globs) and optionally `pin_names` (the connector's own
    signal names, e.g. "*_1v8")."""
    if dom.get("nets") and net_matches(net, aliases, list(dom["nets"])):
        return True
    parts, names = dom.get("parts") or [], dom.get("pin_names") or ["*"]
    for t in terms:
        if any(fnmatch.fnmatch(t.part.address, p) for p in parts) and any(
            fnmatch.fnmatch(n.lower(), g.lower())
            for n in (t.pin.names or [t.pin.number])
            for g in names
        ):
            return True
    return False


def check_levels(ctx: Ctx) -> None:
    domains = ctx.constraints.get("logic_domains") or []
    for net in sorted(ctx.design.nets):
        if ctx.is_ground(net):
            continue
        terms = _terms(ctx, net)
        lv = {id(t): levels(ctx, t) for t in terms}
        sources = [t for t in terms if t.role in _SOURCES]
        sinks: list = [t for t in terms if t.role in _SINKS and lv[id(t)]]
        aliases = ctx.design.nets[net].aliases
        for dom in domains:
            if _in_domain(net, aliases, terms, dom):
                d = _Domain(dom)
                lv[id(d)] = _domain_levels(dom)
                sinks.append(d)
                break
        if not sources or not sinks:
            continue
        pull_v, pull_src = _pullup_v(ctx, net)
        for s in sources:
            sl = lv[id(s)] or Levels()
            if s.role == "open_drain":
                high, high_src = pull_v, pull_src
            else:
                high = sl.voh if sl.voh is not None else None
                high_src = sl.src
            # the most the pin can put on the net: the pull-up rail, else its supply
            top = pull_v if s.role == "open_drain" else (sl.supply_v or high)
            for r in sinks:
                if isinstance(r, _Domain):
                    where = dict(part=s.part.address, pin=s.pin.number, net=net)
                elif r.part.address == s.part.address:
                    continue
                else:
                    where = dict(part=r.part.address, pin=r.pin.number, net=net)
                rl = lv[id(r)]
                assert rl is not None
                if top is not None and rl.vmax is not None and top > rl.vmax + 1e-6:
                    ctx.emit(
                        "logic.overvoltage",
                        S.ERROR,
                        f"{s.label} drives up to {top:.2f} V into {r.label}, "
                        f"whose absolute maximum is {rl.vmax:.2f} V",
                        cite=rl.src,
                        **where,
                    )
                if high is not None and rl.vih is not None and high < rl.vih - 1e-6:
                    ctx.emit(
                        "logic.high_too_low",
                        S.ERROR,
                        f"{s.label} high is {high:.2f} V ({high_src}); "
                        f"{r.label} needs VIH >= {rl.vih:.2f} V",
                        cite=rl.src,
                        **where,
                    )
                low = sl.vol
                if low is not None and rl.vil is not None and low > rl.vil + 1e-6:
                    ctx.emit(
                        "logic.low_too_high",
                        S.ERROR,
                        f"{s.label} low is {low:.2f} V; "
                        f"{r.label} needs VIL <= {rl.vil:.2f} V",
                        cite=rl.src,
                        **where,
                    )


_PIN_HEAD = re.compile(r"\(pin\s+(\w+)\s+\w+")
_PIN_NAME = re.compile(r'\(name\s+"((?:[^"\\]|\\.)*)"')
_PIN_NUM = re.compile(r'\(number\s+"((?:[^"\\]|\\.)*)"')


def read_symbol_pins(path: Path) -> dict[str, tuple[str, str]]:
    """{number: (name, electrical type)} for every pin in a .kicad_sym file."""
    text = path.read_text(errors="replace")
    heads = list(_PIN_HEAD.finditer(text))
    out: dict[str, tuple[str, str]] = {}
    for i, h in enumerate(heads):
        chunk = text[h.end() : heads[i + 1].start() if i + 1 < len(heads) else None]
        name, num = _PIN_NAME.search(chunk), _PIN_NUM.search(chunk)
        if num:
            out.setdefault(num.group(1), (name.group(1) if name else "", h.group(1)))
    return out


def check_symbols(ctx: Ctx) -> None:
    for addr, part in sorted(ctx.design.parts.items()):
        if not part.symbol:
            continue
        path = Path(part.symbol)
        if not path.is_absolute() and part.source_dir is not None:
            path = part.source_dir / path
        if not path.exists():
            ctx.emit(
                "symbol.missing",
                S.WARNING,
                f"symbol file {part.symbol} not found",
                part=addr,
            )
            continue
        sym = read_symbol_pins(path)
        if not sym:
            continue
        for num, pin in sorted(part.pins.items(), key=lambda t: _natkey(t[0])):
            if num not in sym:
                ctx.emit(
                    "symbol.pin_missing",
                    S.ERROR if pin.net and ctx.net_size(pin.net) > 1 else S.WARNING,
                    f"pin {num} ({'/'.join(pin.names) or 'unnamed'}) is not in "
                    f"{path.name}: it will not appear on the schematic",
                    part=addr,
                    pin=num,
                    net=pin.net,
                )
                continue
            name, etype = sym[num]
            if name and name != "~" and pin.names and not _names_agree(pin.names, name):
                ctx.emit(
                    "symbol.name_mismatch",
                    S.WARNING,
                    f"symbol calls pin {num} {name!r}; the component calls it "
                    f"{'/'.join(pin.names)!r}",
                    part=addr,
                    pin=num,
                    net=pin.net,
                )
            if etype == "no_connect" and pin.net and ctx.net_size(pin.net) > 1:
                ctx.emit(
                    "symbol.nc_connected",
                    S.WARNING,
                    f"symbol marks pin {num} no_connect but it is on {pin.net}",
                    part=addr,
                    pin=num,
                    net=pin.net,
                )
        extra = sorted(set(sym) - set(part.pins), key=_natkey)
        if extra:
            ctx.emit(
                "symbol.pin_extra",
                S.INFO,
                f"{path.name} has pins the component does not declare: "
                f"{', '.join(extra[:12])}{' ...' if len(extra) > 12 else ''}",
                part=addr,
            )


def run(ctx: Ctx) -> None:
    check_contention(ctx)
    check_levels(ctx)
    check_symbols(ctx)
