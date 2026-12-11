"""Run the pre-layout checks on a netlist JSON (no atopile compile).

    python -m atopile.prelayout DESIGN.json --project DIR [--build NAME] [--out BASE]

DIR holds prelayout.yaml and parts/profiles (as for `ato build -t prelayout`).
A "constraints" object in DESIGN.json is merged over prelayout.yaml, so a board
script can pass the geometry it actually uses (e.g. `layout_intent`).
Writes BASE.prelayout.{json,txt} and BASE.layout-constraints.json and exits 1
when there are errors (or warnings, with `fail_on: warning`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from atopile.prelayout.constraints import Constraints, merge
from atopile.prelayout.model import design_from_dict
from atopile.prelayout.report import Severity
from atopile.prelayout.runner import run_checks, write_outputs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atopile.prelayout")
    ap.add_argument("design", type=Path)
    ap.add_argument("--project", type=Path, default=Path("."))
    ap.add_argument("--build", default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument(
        "--footprints",
        type=Path,
        default=None,
        help="folder footprint paths are relative to (default: --project)",
    )
    args = ap.parse_args(argv)
    data = json.loads(args.design.read_text())
    design = design_from_dict(
        data, base_dir=(args.footprints or args.project).resolve()
    )
    design.name = design.name or args.design.stem
    c = Constraints.load(args.project.resolve(), args.build)
    if isinstance(data.get("constraints"), dict):
        c.raw = merge(c.raw, data["constraints"])
    ctx = run_checks(design, c)
    out = args.out or args.design.with_suffix("")
    paths = write_outputs(ctx, out)
    print(ctx.report.render())
    print("wrote", *paths)
    fail_on = str(c.get("fail_on", "error")).lower()
    r = ctx.report
    if fail_on == "error" and r.count(Severity.ERROR):
        return 1
    if fail_on == "warning" and (r.count(Severity.ERROR) or r.count(Severity.WARNING)):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
