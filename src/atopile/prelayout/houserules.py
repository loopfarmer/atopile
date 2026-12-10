"""Fab-house limits from edaloop's house-rule packages.

edaloop (`edaloop.houserules.select`) owns the house data: recipes, built
packages, statuses and citations. atopile only reads a selection. No house's
numbers live in atopile.

`load(constraints)` returns a `HouseLimits` or a reason it could not:
  - edaloop importable (installed, or `edaloop_src` / `ATO_EDALOOP_SRC` on the path)
  - a package built for the house (`edaloop rules build <house> ...`)
Tests pass a plain dict instead (`HouseLimits.from_dict`).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class HouseLimits:
    selector: str
    min_width_outer: float | None = None
    min_width_inner: float | None = None
    min_space_outer: float | None = None
    min_space_inner: float | None = None
    edge_clearance: float | None = None
    hole_clearance: float | None = None
    through: dict[str, float] = field(default_factory=dict)  # drill, pad, ring
    micro: dict[str, float] = field(default_factory=dict)
    via_fill_min_drill: float | None = None
    through_aspect_max: float | None = None
    cites: dict[str, str] = field(default_factory=dict)
    draft: bool = False
    """True when any value read is not yet signed off (edaloop `draft`)."""

    def cite(self, key: str) -> str:
        return self.cites.get(key, f"house rules {self.selector}")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "HouseLimits":
        return cls(**d)

    def to_dict(self) -> dict:
        from dataclasses import asdict

        return asdict(self)


def _import_select(src: str | None):
    try:
        from edaloop.houserules import select  # type: ignore[import-not-found]

        return select
    except ImportError:
        pass
    for cand in (src, os.environ.get("ATO_EDALOOP_SRC")):
        if cand:
            p = str(Path(cand).expanduser())
            if p not in sys.path:
                sys.path.append(p)
            try:
                from edaloop.houserules import select  # type: ignore[import-not-found]

                return select
            except ImportError:
                continue
    return None


def _num(rules, key: str) -> float | None:
    try:
        return rules.mm(key)
    except Exception:  # noqa: BLE001 - unpublished or non-numeric keys
        return None


def load(
    selector: str, context: dict | None, src: str | None
) -> tuple[HouseLimits | None, str]:
    select = _import_select(src)
    if select is None:
        return None, "edaloop not importable (install it or set edaloop_src)"
    try:
        rules = select(selector, context=context or {})
    except Exception as e:  # noqa: BLE001
        return None, f"edaloop could not select {selector!r}: {e}"
    rc = rules.router_constraints()
    vg = rules.via_geometry()
    cites: dict[str, str] = {}
    for kind in ("through", "micro"):
        cites.update(vg.get(kind, {}).get("cite", {}))
    for key in (
        "copper.outer.min_width",
        "copper.inner.min_width",
        "copper.outer.min_space",
        "copper.inner.min_space",
        "drill.to_copper",
        "copper.to_edge",
        "via.fill.min_drill",
        "drill.mech.aspect_ratio",
    ):
        try:
            cites[key] = rules.cite(key)
        except Exception:  # noqa: BLE001
            pass
    limits = HouseLimits(
        selector=selector,
        min_width_outer=rc.get("outer_min_width_mm"),
        min_width_inner=rc.get("inner_min_width_mm"),
        min_space_outer=rc.get("outer_min_space_mm"),
        min_space_inner=rc.get("inner_min_space_mm"),
        edge_clearance=rc.get("edge_clearance_mm"),
        hole_clearance=rc.get("hole_clearance_mm"),
        through={k: v for k, v in vg.get("through", {}).items() if k != "cite"},
        micro={k: v for k, v in vg.get("micro", {}).items() if k != "cite"},
        via_fill_min_drill=_num(rules, "via.fill.min_drill"),
        through_aspect_max=_num_plain(rules, "drill.mech.aspect_ratio"),
        cites=cites,
        draft=any("status: draft" in c or "needs_review" in c for c in cites.values()),
    )
    return limits, ""


def _num_plain(rules, key: str) -> float | None:
    try:
        v = rules.number(key)
        return float(v) if v is not None else None
    except Exception:  # noqa: BLE001
        return None
