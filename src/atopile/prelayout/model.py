"""Plain netlist model the pre-layout checks run on.

Extracted from the instantiated atopile graph before any footprint is loaded
(`extract.py`), or built directly in tests. Nothing here touches the graph, so
every check is a pure function of a `Design` plus profiles and constraints.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Pin:
    number: str
    """Footprint pad label the pin attaches to (`pin 7` -> "7")."""
    names: list[str] = field(default_factory=list)
    """Signal names the component gives this pin (`signal EN ~ pin 7`)."""
    net: str | None = None


@dataclass
class Part:
    address: str
    """Hierarchical instance name, e.g. `supply.avdd_low_ldo.reg`."""
    manufacturer: str
    mpn: str
    footprint: str
    """Footprint file as written in the component (relative to `source_dir`)."""
    source_dir: Path | None = None
    component: str = ""
    """Component type name in the .ato source."""
    pins: dict[str, Pin] = field(default_factory=dict)
    designator_prefix: str = ""
    value: str = ""
    source: str = ""
    """`file:line` of the component definition, when known."""
    symbol: str = ""
    """Schematic symbol file as written in the component (relative to `source_dir`)."""

    @property
    def footprint_path(self) -> Path | None:
        if not self.footprint:
            return None
        p = Path(self.footprint)
        if p.is_absolute() or self.source_dir is None:
            return p
        return self.source_dir / p

    def pin_by_name(self, name: str) -> Pin | None:
        key = name.upper()
        for pin in self.pins.values():
            if any(n.upper() == key for n in pin.names):
                return pin
        return None

    @property
    def kind(self) -> str:
        """Coarse kind from the designator prefix (R, C, L, U, ...)."""
        return (self.designator_prefix or "").upper()


@dataclass
class Net:
    name: str
    pins: list[tuple[str, str]] = field(default_factory=list)
    """(part address, pin number)."""
    aliases: list[str] = field(default_factory=list)
    """Other interface names on the same net (hierarchical signal names)."""


@dataclass
class Design:
    parts: dict[str, Part] = field(default_factory=dict)
    nets: dict[str, Net] = field(default_factory=dict)
    name: str = ""

    def add_part(self, part: Part) -> Part:
        self.parts[part.address] = part
        return part

    def connect(self, net_name: str, *members: tuple[str, str]) -> Net:
        """Test helper: put (part, pin) members on a net, creating it."""
        net = self.nets.setdefault(net_name, Net(net_name))
        for addr, num in members:
            pin = self.parts[addr].pins.setdefault(num, Pin(num))
            if pin.net and pin.net != net_name:
                raise ValueError(f"{addr}.{num} already on {pin.net}")
            pin.net = net_name
            if (addr, num) not in net.pins:
                net.pins.append((addr, num))
        return net

    def net_of(self, address: str, pin: str) -> Net | None:
        part = self.parts.get(address)
        if part is None or pin not in part.pins or part.pins[pin].net is None:
            return None
        return self.nets.get(part.pins[pin].net)

    def parts_on(self, net: str) -> list[tuple[Part, Pin]]:
        out = []
        for addr, num in self.nets[net].pins if net in self.nets else []:
            part = self.parts[addr]
            out.append((part, part.pins[num]))
        return out

    def two_terminal_bridges(self, net: str, kind: str) -> list[tuple[Part, str]]:
        """Two-pin parts of `kind` (R, C, L, FB) with one side on `net`.

        Returns (part, other_net) pairs.
        """
        out = []
        for part, pin in self.parts_on(net):
            if part.kind != kind or len(part.pins) != 2:
                continue
            other = next(p for n, p in part.pins.items() if n != pin.number)
            if other.net is not None and other.net != net:
                out.append((part, other.net))
        return out


def design_from_dict(data: dict, base_dir: Path | None = None) -> Design:
    """Build a Design from plain JSON, for netlists that don't come from atopile
    (e.g. a Python board builder). Schema `atopile.prelayout-design/1`:

        {"name": "...",
         "parts": {"U1": {"mpn": "...", "manufacturer": "...",
                          "footprint": "x.kicad_mod", "prefix": "U", "value": "10k",
                          "pins": {"1": {"names": ["VIN"]}, ...}}},
         "nets": {"GND": ["U1.4", "C1.2"], ...}}

    Footprint paths are relative to `base_dir`. Also accepts this module's own
    `asdict(Design)` output (what `ato build -t prelayout` writes as .design.json).
    """
    d = Design(name=data.get("name", ""))
    for addr, p in (data.get("parts") or {}).items():
        part = Part(
            address=addr,
            manufacturer=p.get("manufacturer", ""),
            mpn=p.get("mpn", ""),
            footprint=p.get("footprint", "") or "",
            symbol=p.get("symbol", "") or "",
            source_dir=Path(p["source_dir"]) if p.get("source_dir") else base_dir,
            component=p.get("component", ""),
            designator_prefix=p.get("prefix", p.get("designator_prefix", "")),
            value=str(p.get("value", "") or ""),
        )
        for num, pin in (p.get("pins") or {}).items():
            pin = pin or {}
            part.pins[str(num)] = Pin(str(num), list(pin.get("names", [])))
        d.add_part(part)
    for name, members in (data.get("nets") or {}).items():
        if isinstance(members, dict):  # asdict(Net)
            aliases = members.get("aliases", [])
            members = [f"{a}.{n}" for a, n in members.get("pins", [])]
        else:
            aliases = []
        pairs = []
        for m in members:
            addr, _, num = m.rpartition(".")
            if addr not in d.parts:
                raise ValueError(f"net {name}: unknown part {addr!r} in {m!r}")
            pairs.append((addr, num))
        d.connect(name, *pairs)
        d.nets[name].aliases = list(aliases)
    return d
