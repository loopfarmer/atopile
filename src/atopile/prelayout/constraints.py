"""Design intent the netlist can't carry: `prelayout.yaml` next to `ato.yaml`.

schema: atopile.prelayout/1
profiles: [parts/profiles]            # extra profile folders (project-relative)
house: examplefab/std/class2          # edaloop house-rule selection
house_context: {copper_oz: 1}
edaloop_src: ~/src/edaloop/src        # only if edaloop isn't importable
board: {layers: 12, thickness_mm: 1.6, stackup_confirmed: false,
        copper_oz: {outer: 1, inner: 0.5}}
ground_nets: [GND]                    # default: names matching GND/AGND/DGND/VSS
rails:                                # nominal voltage of a net, and external budgets
  FMC_3P3V: {voltage: 3.3, source: external, budget_a: 3.0, cite: "VITA 57.1"}
loads: [{net: X, current_a: 0.2, note: "..."}]
net_classes:
  DIFF100: {impedance_ohm: 100, diff: true, width_mm: 0.1, gap_mm: 0.12,
            max_skew_mm: 0.05, nets: ["*jesd*", "*clk*"]}
diff_pairs: {auto: true, pairs: [[A_P, A_N]], ignore: ["*sync*"]}
length_groups: {JESD_AB: {nets: ["*jesd_ab*"], max_delta_mm: 1.0}}
layout_intent:                        # geometry the layout tool will use
  vias: {through: {drill: 0.2, pad: 0.41}, micro: {drill: 0.15, pad: 0.32}}
  min_track_mm: {outer: 0.105, inner: 0.1}
  min_space_mm: 0.1016
  via_in_pad: {signal: false, filled: false}
rf: {band_mhz: [470, 608], sample_rate_mhz: 450,
     chains: [{name: ch1, stages: [addr1, addr2], alias_rejection_db: 40}]}
waive: [{check: pin.floating, part: "fmc", note: "unused FMC pins"}]
builds: {<build name>: {...same keys, merged over the top level...}}
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SCHEMA = "atopile.prelayout/1"
FILENAME = "prelayout.yaml"

_DEFAULT_GND = re.compile(r"(^|[._])(A|D|P|S|CHASSIS_)?(GND|VSS|GROUND)(\d*)$", re.I)


def merge(a: dict, b: dict) -> dict:
    """Deep-merge b over a (dicts merge, everything else replaces)."""
    return _merge(a, b)


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Constraints:
    raw: dict[str, Any] = field(default_factory=dict)
    root: Path = Path(".")
    path: Path | None = None

    @classmethod
    def load(cls, project_dir: Path, build: str | None = None) -> "Constraints":
        path = project_dir / FILENAME
        if not path.exists():
            return cls(raw={}, root=project_dir, path=None)
        raw = yaml.safe_load(path.read_text()) or {}
        if raw.get("schema", SCHEMA) != SCHEMA:
            raise ValueError(f"{path}: schema must be {SCHEMA!r}")
        per_build = (raw.pop("builds", None) or {}).get(build or "", {}) or {}
        return cls(raw=_merge(raw, per_build), root=project_dir, path=path)

    @classmethod
    def from_dict(cls, raw: dict, root: Path = Path(".")) -> "Constraints":
        return cls(raw=raw, root=root)

    def get(self, key: str, default=None):
        return self.raw.get(key, default)

    # ---- profiles / house ---------------------------------------------------

    def profile_dirs(self) -> list[Path]:
        dirs = [self.root / d for d in self.raw.get("profiles", [])]
        for d in ("parts/profiles", "profiles"):
            p = self.root / d
            if p not in dirs:
                dirs.append(p)
        env = os.environ.get("ATO_PART_PROFILES")
        if env:
            dirs.extend(Path(p).expanduser() for p in env.split(os.pathsep) if p)
        return dirs

    # ---- nets -----------------------------------------------------------------

    def is_ground(self, net: str) -> bool:
        names = self.raw.get("ground_nets")
        if names:
            return any(fnmatch.fnmatchcase(net, n) for n in names)
        return bool(_DEFAULT_GND.search(net))

    def rail(self, net: str) -> dict | None:
        rails = self.raw.get("rails") or {}
        if net in rails:
            return rails[net] or {}
        for pattern, spec in rails.items():
            if any(c in pattern for c in "*?[") and fnmatch.fnmatchcase(net, pattern):
                return spec or {}
        return None

    def waived(self, check: str, part: str | None, net: str | None, pin: str | None):
        for w in self.raw.get("waive") or []:
            if not fnmatch.fnmatchcase(check, w.get("check", "*")):
                continue
            if "part" in w and not fnmatch.fnmatchcase(part or "", w["part"]):
                continue
            if "net" in w and not fnmatch.fnmatchcase(net or "", w["net"]):
                continue
            if "pin" in w and str(w["pin"]) != (pin or ""):
                continue
            return w
        return None


def net_matches(net: str, aliases: list[str], patterns: list[str]) -> bool:
    names = [net, *aliases]
    return any(fnmatch.fnmatch(n.lower(), p.lower()) for n in names for p in patterns)
