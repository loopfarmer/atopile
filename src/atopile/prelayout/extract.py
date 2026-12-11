"""Build a `Design` from the instantiated atopile graph.

Runs before any footprint is loaded: pins are read from the component's
`pin N` leads (their pad-match regex), nets from interface connectivity. So the
checks still run when a footprint file is missing or wrong, which is one of the
things they report.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import faebryk.core.faebrykpy as fbrk
import faebryk.core.node as fabll
import faebryk.library._F as F
from atopile.prelayout.model import Design, Net, Part, Pin
from faebryk.library.Lead import can_attach_to_pad_by_name, is_lead

logger = logging.getLogger(__name__)

_PIN_RE = re.compile(r"^\^(.*)\$$")


def _pin_label(lead_node: fabll.Node) -> str:
    lead = lead_node.get_trait(is_lead)
    if attach := lead.try_get_trait(can_attach_to_pad_by_name):
        pattern = attach.regex_.get().extract_singleton()
        if m := _PIN_RE.match(pattern):
            return re.sub(r"\\(.)", r"\1", m.group(1))
        return pattern
    return lead_node.get_name()


def _rel_name(node: fabll.Node, root: fabll.Node) -> str:
    name = node.get_full_name(include_uuid=False)
    root_name = root.get_full_name(include_uuid=False)
    if root_name and name.startswith(root_name + "."):
        return name[len(root_name) + 1 :]
    return name


def _source_of(module: fabll.Node) -> str:
    try:
        from atopile.compiler.ast_visitor import ASTVisitor

        chunk = ASTVisitor.get_source_chunk(module.instance)  # type: ignore[arg-type]
        if chunk is not None:
            loc = chunk.loc.get()
            return f"{chunk.get_path()}:{loc.get_start_line()}"
    except Exception:  # noqa: BLE001 - source info is best effort
        pass
    return ""


def _direct_neighbours(node: fabll.Node) -> list[int]:
    """UUIDs of nodes joined to `node` by a direct interface-connection edge."""
    out: list[int] = []
    me = node.instance.node().get_uuid()

    def collect(ctx: list[int], edge) -> None:
        e = edge.edge()
        a, b = e.source().get_uuid(), e.target().get_uuid()
        ctx.append(b if a == me else a)

    node.instance.visit_edges_of_type(
        edge_type=fbrk.EdgeInterfaceConnection.get_tid(), ctx=out, f=collect
    )
    return out


def _is_removed(module: fabll.Node) -> bool:
    return any(node.has_trait(F.has_part_removed) for node, _ in module.get_hierarchy())


def extract_design(app: fabll.Node) -> Design:
    design = Design(name=app.get_full_name(include_uuid=False) or "app")
    lead_owner: dict[fabll.Node, tuple[str, str]] = {}

    for module in app.get_children(
        direct_only=False, types=fabll.Node, required_trait=F.is_atomic_part
    ):
        if _is_removed(module):
            continue
        atomic = module.get_trait(F.is_atomic_part)
        source_dir: Path | None = None
        try:
            source_dir = atomic.get_source_dir()
        except Exception:  # noqa: BLE001 - python-defined parts have no ato block
            source_dir = None
        prefix = ""
        if dp := module.try_get_trait(F.has_designator_prefix):
            prefix = dp.get_prefix()
        part = Part(
            address=_rel_name(module, app),
            manufacturer=atomic.get_manufacturer(),
            mpn=atomic.get_partnumber(),
            footprint=atomic.get_footprint(),
            source_dir=source_dir,
            component=module.get_type_name() or "",
            designator_prefix=prefix,
            source=_source_of(module),
        )
        try:
            part.symbol = atomic.get_symbol() or ""
        except Exception:  # noqa: BLE001 - symbol is optional
            part.symbol = ""
        leads = [
            c
            for c in module.get_children(direct_only=True, types=fabll.Node)
            if c.has_trait(is_lead)
        ]
        siblings = {
            c
            for c in module.get_children(direct_only=True, types=fabll.Node)
            if c.has_trait(fabll.is_interface)
        }
        by_uuid = {c.instance.node().get_uuid(): c for c in siblings}
        for lead in leads:
            label = _pin_label(lead)
            pin = part.pins.setdefault(label, Pin(label))
            # Only the component's own `signal X ~ pin N` lines name a pin:
            # direct connection edges, not everything wired to it outside.
            for other in _direct_neighbours(lead):
                sib = by_uuid.get(other)
                if sib is not None and not sib.has_trait(is_lead):
                    nm = sib.get_name()
                    if nm not in pin.names:
                        pin.names.append(nm)
            lead_owner[lead] = (part.address, label)
        design.add_part(part)

    # Nets: connectivity of the leads.
    remaining = set(lead_owner)
    used_names: set[str] = set()
    while remaining:
        lead = remaining.pop()
        connected = set(
            lead.get_trait(fabll.is_interface).get_connected(include_self=True)
        )
        members = [n for n in connected if n in lead_owner]
        remaining.difference_update(members)
        name, aliases = _name_net(connected, lead_owner, app)
        base, i = name, 1
        while name in used_names:
            i += 1
            name = f"{base}_{i}"
        used_names.add(name)
        net = Net(name=name, aliases=aliases)
        for m in sorted(members, key=lambda n: lead_owner[n]):
            addr, label = lead_owner[m]
            design.parts[addr].pins[label].net = name
            net.pins.append((addr, label))
        design.nets[name] = net
    return design


def _name_net(
    connected: set[fabll.Node],
    lead_owner: dict[fabll.Node, tuple[str, str]],
    app: fabll.Node,
) -> tuple[str, list[str]]:
    for node in connected:
        if sug := node.try_get_trait(F.has_net_name_suggestion):
            try:
                return sug.name, []
            except Exception:  # noqa: BLE001
                pass
    candidates = []
    for node in connected:
        if node in lead_owner or node.has_trait(is_lead):
            continue
        rel = _rel_name(node, app)
        parent = node.get_parent()
        # A component's own pin names are not net names.
        if parent is not None and parent[0].has_trait(F.is_atomic_part):
            continue
        candidates.append(rel)
    if not candidates:
        # Unnamed net: name it after its first pin, by the pin's own signal
        # name when the component gives one (`N_u1.DAP` rather than `N_u1.58`).
        lead = min(
            (n for n in connected if n in lead_owner), key=lambda n: lead_owner[n]
        )
        addr, label = lead_owner[lead]
        names = [
            other.get_name()
            for other in connected
            if other not in lead_owner
            and (p := other.get_parent()) is not None
            and p[0].has_trait(F.is_atomic_part)
            and _rel_name(p[0], app) == addr
        ]
        return f"N_{addr}.{sorted(names)[0] if names else label}", []
    candidates.sort(key=lambda s: (s.count("."), len(s), s))
    return candidates[0], candidates[1:]
