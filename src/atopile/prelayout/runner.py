"""Run every pre-layout check on a design and write the report and the
layout constraints."""

from __future__ import annotations

import logging
from pathlib import Path

from atopile.prelayout import houserules
from atopile.prelayout.checks import fab, logic, parts, power, rf, signal
from atopile.prelayout.constraints import Constraints
from atopile.prelayout.context import Ctx
from atopile.prelayout.model import Design
from atopile.prelayout.profiles import ProfileLibrary
from atopile.prelayout.report import Report, Severity

logger = logging.getLogger(__name__)

GROUPS = [
    ("bom", parts.check_bom),
    ("footprint", parts.check_footprints),
    ("pinmap", parts.check_pinmap),
    ("pin", parts.check_pin_roles),
    ("rule", parts.check_pin_rules),
    ("signal", signal.run),  # before power: rail widths read the net classes
    ("power", power.run),
    ("logic", logic.run),  # after power: levels read the rail voltages
    ("fab", fab.run),
    ("rf", rf.run),
]


def run_checks(
    design: Design,
    constraints: Constraints,
    profiles: ProfileLibrary | None = None,
    house: houserules.HouseLimits | None = None,
    load_house: bool = True,
) -> Ctx:
    if profiles is None:
        profiles = ProfileLibrary.load(constraints.profile_dirs())
    reason = ""
    if house is None and load_house and constraints.get("house"):
        house, reason = houserules.load(
            constraints.get("house"),
            constraints.get("house_context"),
            constraints.get("edaloop_src"),
        )
    ctx = Ctx(
        design=design,
        profiles=profiles,
        constraints=constraints,
        house=house,
        house_reason=reason,
    )
    for err in profiles.errors:
        ctx.emit("profile.invalid", Severity.ERROR, err)
    if constraints.get("house") and house is None:
        ctx.report.checks_skipped["fab (house)"] = reason
    elif not constraints.get("house"):
        ctx.report.checks_skipped["fab (house)"] = "no house selected in prelayout.yaml"
    for name, fn in GROUPS:
        fn(ctx)
        ctx.report.checks_run.append(name)
    ctx.report.stats.update(
        parts=len(design.parts),
        nets=len(design.nets),
        profiled_parts=len(ctx.profile_of),
        profiles_loaded=len(profiles.profiles),
    )
    return ctx


def write_outputs(ctx: Ctx, output_base: Path) -> tuple[Path, Path, Path]:
    from atopile.prelayout import layout

    output_base.parent.mkdir(parents=True, exist_ok=True)
    rep_json = output_base.with_suffix(".prelayout.json")
    rep_txt = output_base.with_suffix(".prelayout.txt")
    lc = output_base.with_suffix(".layout-constraints.json")
    ctx.report.write_json(rep_json)
    rep_txt.write_text(ctx.report.render() + "\n")
    layout.write(ctx, lc)
    return rep_json, rep_txt, lc


def run_for_build(app, project_dir: Path, output_base: Path, build_name: str) -> Report:
    from atopile.errors import UserException
    from atopile.prelayout.extract import extract_design

    design = extract_design(app)
    design.name = build_name
    constraints = Constraints.load(project_dir, build_name)
    ctx = run_checks(design, constraints)
    rep_json, rep_txt, lc = write_outputs(ctx, output_base)
    r = ctx.report
    summary = (
        f"pre-layout: {r.count(Severity.ERROR)} errors, {r.count(Severity.WARNING)} "
        f"warnings, {r.count(Severity.INFO)} info ({len(design.parts)} parts, "
        f"{len(design.nets)} nets, {len(ctx.profile_of)} profiled); report {rep_txt}, "
        f"layout constraints {lc}"
    )
    for f in r.sorted():
        if f.severity == Severity.ERROR:
            logger.error(f.render())
        elif f.severity == Severity.WARNING:
            logger.warning(f.render())
    logger.info(summary)
    fail_on = str(constraints.get("fail_on", "error")).lower()
    if fail_on == "error" and r.count(Severity.ERROR):
        raise UserException(summary)
    if fail_on == "warning" and (r.count(Severity.ERROR) or r.count(Severity.WARNING)):
        raise UserException(summary)
    return r
