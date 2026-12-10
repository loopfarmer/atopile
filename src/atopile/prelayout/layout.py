"""The layout input: netlist + net classes + diff pairs + length groups +
rail widths + house floors, as one JSON the router/builder reads instead of
hard-coding them.

Schema `atopile.layout-constraints/1`. Nets are identified by name *and* by
their member pins (`part address`:`pin`), so a consumer with its own reference
designators can match them up without relying on names.
"""

from __future__ import annotations

import json
from pathlib import Path

from atopile.prelayout.constraints import net_matches
from atopile.prelayout.context import Ctx


def build(ctx: Ctx) -> dict:
    c = ctx.constraints
    classes = c.get("net_classes") or {}
    house = ctx.house
    out_classes = {}
    for name, spec in classes.items():
        members = sorted(n for n, cls in ctx.net_class_of.items() if cls == name)
        out_classes[name] = {k: v for k, v in spec.items() if k != "nets"} | {
            "members": members
        }
    # Power rails become classes of their own when they carry current.
    rails = []
    for net, r in sorted(ctx.rails.items()):
        entry = {
            "net": net,
            **{k: v for k, v in r.items() if k not in ("budget_cite",)},
        }
        rails.append(entry)
    pairs = []
    for p in ctx.diff_pairs:
        spec = classes.get(p.get("class") or "", {})
        pairs.append(
            {
                "p": p["p"],
                "n": p["n"],
                "class": p.get("class"),
                "source": p["source"],
                "max_skew_mm": spec.get("max_skew_mm"),
                "gap_mm": spec.get("gap_mm"),
                "width_mm": spec.get("width_mm"),
                "impedance_ohm": spec.get("impedance_ohm"),
            }
        )
    groups = []
    for name, spec in (c.get("length_groups") or {}).items():
        nets = sorted(
            n
            for n, net in ctx.design.nets.items()
            if net_matches(n, net.aliases, spec.get("nets", []))
        )
        groups.append(
            {
                "name": name,
                "nets": nets,
                **{k: v for k, v in spec.items() if k != "nets"},
            }
        )
    nets = [
        {
            "name": n,
            "aliases": net.aliases,
            "class": ctx.net_class_of.get(n),
            "pins": [f"{a}:{p}" for a, p in net.pins],
        }
        for n, net in sorted(ctx.design.nets.items())
    ]
    parts = [
        {
            "address": a,
            "mpn": p.mpn,
            "manufacturer": p.manufacturer,
            "footprint": str(p.footprint_path) if p.footprint_path else None,
            "designator_prefix": p.designator_prefix,
            "profile": ctx.profile_of[a].path.name if a in ctx.profile_of else None,
        }
        for a, p in sorted(ctx.design.parts.items())
    ]
    return {
        "schema": "atopile.layout-constraints/1",
        "design": ctx.design.name,
        "house": house.to_dict() if house else None,
        "board": c.get("board") or {},
        "layout_intent": c.get("layout_intent") or {},
        "net_classes": out_classes,
        "diff_pairs": pairs,
        "length_groups": groups,
        "rails": rails,
        "parts": parts,
        "nets": nets,
        "kicad": kicad_net_settings(ctx, out_classes),
    }


def kicad_net_settings(ctx: Ctx, classes: dict) -> dict:
    """A `.kicad_pro` `net_settings` fragment: one class per net class, with
    exact-name patterns (KiCad 7+ `netclass_patterns`)."""
    house = ctx.house
    kc = []
    patterns = []
    for name, spec in classes.items():
        entry = {"name": name}
        if spec.get("width_mm") is not None:
            entry["track_width"] = spec["width_mm"]
        if spec.get("gap_mm") is not None:
            entry["diff_pair_gap"] = spec["gap_mm"]
            entry["diff_pair_width"] = spec.get("width_mm")
        if spec.get("clearance_mm") is not None:
            entry["clearance"] = spec["clearance_mm"]
        elif house and house.min_space_inner:
            entry["clearance"] = max(house.min_space_inner, house.min_space_outer or 0)
        via = (
            (ctx.constraints.get("layout_intent") or {})
            .get("vias", {})
            .get(spec.get("via", "through"), {})
        )
        if via.get("drill"):
            entry["via_drill"] = via["drill"]
            entry["via_diameter"] = via.get("pad")
        kc.append(entry)
        for n in spec["members"]:
            patterns.append({"netclass": name, "pattern": n})
    return {"classes": kc, "netclass_patterns": patterns}


def write(ctx: Ctx, path: Path) -> dict:
    data = build(ctx)
    path.write_text(json.dumps(data, indent=1, default=str))
    return data
