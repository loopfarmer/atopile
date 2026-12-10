"""Everything a check can read, computed once."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from atopile.prelayout.constraints import Constraints
from atopile.prelayout.houserules import HouseLimits
from atopile.prelayout.model import Design, Part, Pin
from atopile.prelayout.profiles import Profile, ProfileLibrary
from atopile.prelayout.report import Finding, Report, Severity

PASSIVE_KINDS = {"R", "C", "L", "FB", "RN", "CN"}
_NC_NAME = re.compile(r"^(NC|DNC|NU|N/?C)(\d+|_\d+)?$", re.I)

_R_VALUE = re.compile(r"^R(\d+)([RKM])(\d*)$", re.I)
_R_PLAIN = re.compile(r"^R(\d+?)(?:0201|0402|0603|0805|1206)?$", re.I)


def parse_ohms(part: Part) -> float | None:
    """Resistance from the part's value or its component name (R4K75, R49R9)."""
    for text in (part.value, part.component.split("::")[-1]):
        if not text:
            continue
        t = text.strip().replace("Ω", "").replace("ohm", "")
        if m := _R_VALUE.match(t):
            mult = {"R": 1, "K": 1e3, "M": 1e6}[m.group(2).upper()]
            return float(f"{m.group(1)}.{m.group(3) or 0}") * mult
        if m := _R_PLAIN.match(t):
            return float(m.group(1))
        m2 = re.match(r"^([\d.]+)\s*([kKmM]?)$", t)
        if m2:
            return (
                float(m2.group(1))
                * {"": 1, "k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6}[m2.group(2)]
            )
    return None


_C_VALUE = re.compile(r"^C(\d+)([pnuµ])(\d{1,2}$)?", re.I)


def parse_farads(part: Part) -> float | None:
    """Capacitance from the value or a component name like C47u10V, C100n0402, C6n8."""
    for text in (part.value, part.component.split("::")[-1]):
        if not text:
            continue
        t = text.strip()
        if m := _C_VALUE.match(t if t.upper().startswith("C") else "C" + t):
            mult = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6}[m.group(2).lower()]
            return float(f"{m.group(1)}.{m.group(3) or 0}") * mult
    return None


@dataclass
class Ctx:
    design: Design
    profiles: ProfileLibrary
    constraints: Constraints
    house: HouseLimits | None = None
    house_reason: str = ""
    report: Report = field(default_factory=lambda: Report(design=""))
    profile_of: dict[str, Profile] = field(default_factory=dict)
    # filled by the power checks, read by the layout export
    rails: dict[str, dict] = field(default_factory=dict)
    net_class_of: dict[str, str] = field(default_factory=dict)
    diff_pairs: list[dict] = field(default_factory=list)
    family_only: set[str] = field(default_factory=set)

    def __post_init__(self):
        self.report.design = self.design.name
        for addr, part in self.design.parts.items():
            if not part.mpn:
                continue
            if p := self.profiles.find(part.mpn):
                self.profile_of[addr] = p
            elif (
                fam := self.profiles.find_family(part.mpn)
            ) is not None and fam.raw.get("orderables"):
                # Same die, unknown suffix (e.g. an invented package code): keep
                # checking against the family; bom.not_orderable reports the MPN.
                self.profile_of[addr] = fam
                self.family_only.add(addr)

    def emit(self, check: str, severity: Severity, message: str, **kw) -> None:
        f = Finding(check=check, severity=severity, message=message, **kw)
        w = self.constraints.waived(check, f.part, f.net, f.pin)
        if w is not None:
            self.report.waived.append(
                {"finding": f.render(), "note": w.get("note", "")}
            )
            return
        self.report.add(f)

    # -- net helpers ------------------------------------------------------------

    def is_ground(self, net: str | None) -> bool:
        return bool(net) and self.constraints.is_ground(net)  # type: ignore[arg-type]

    def net_size(self, net: str | None) -> int:
        if net is None or net not in self.design.nets:
            return 0
        return len(self.design.nets[net].pins)

    def is_floating(self, pin: Pin) -> bool:
        return pin.net is None or self.net_size(pin.net) <= 1

    def looks_nc(self, pin: Pin) -> bool:
        return any(_NC_NAME.match(n) for n in pin.names)

    def pins_by_profile_name(self, part: Part, name: str) -> list[Pin]:
        prof = self.profile_of.get(part.address)
        if prof is None:
            p = part.pin_by_name(name)
            return [p] if p else []
        try:
            nums = prof.resolve_pins(name)
        except Exception:  # noqa: BLE001
            return []
        return [part.pins[n] for n in nums if n in part.pins]

    def net_of_named(self, part: Part, name: str) -> str | None:
        if name.lower() in ("gnd", "ground"):
            for pin in self.pins_by_profile_name(part, "GND"):
                if pin.net:
                    return pin.net
            return None
        pins = self.pins_by_profile_name(part, name)
        nets = {p.net for p in pins if p.net}
        return sorted(nets)[0] if nets else None

    def resistors_between(self, a: str, b: str | None) -> list[Part]:
        """Resistors from net a to net b (b=None: to any ground net)."""
        out = []
        for part, other in self.design.two_terminal_bridges(a, "R"):
            if (b is None and self.is_ground(other)) or other == b:
                out.append(part)
        return out

    def resistor_path_ohms(self, a: str, b: str, max_hops: int = 3) -> float | None:
        """Series resistance a -> b through resistor chains whose inner nets
        have exactly two pins (no taps). None if there is no such path."""
        frontier = [(a, 0.0, 0)]
        seen = {a}
        while frontier:
            net, ohms, hops = frontier.pop()
            for part, other in self.design.two_terminal_bridges(net, "R"):
                r = parse_ohms(part)
                total = ohms + (r if r is not None else float("nan"))
                if other == b:
                    return total
                if (
                    hops + 1 < max_hops
                    and other not in seen
                    and self.net_size(other) == 2
                ):
                    seen.add(other)
                    frontier.append((other, total, hops + 1))
        return None

    def caps_to_ground(self, net: str) -> list[Part]:
        return [
            part
            for part, other in self.design.two_terminal_bridges(net, "C")
            if self.is_ground(other)
        ]
