"""Fab-house limits applied to the geometry the layout is going to use.

The layout intent (`layout_intent` and net-class geometry in prelayout.yaml) is
what the router/builder will draw with. Checking it against the house before
layout catches "every via is below the house minimum" as one finding instead
of 1,466 DRC markers after routing - or none, if the board setup floors were
lowered to make DRC pass.
"""

from __future__ import annotations

from atopile.prelayout.context import Ctx
from atopile.prelayout.report import Severity as S


def run(ctx: Ctx) -> None:
    board = ctx.constraints.get("board") or {}
    classes = ctx.constraints.get("net_classes") or {}
    if any(spec.get("impedance_ohm") for spec in classes.values()) and not board.get(
        "stackup_confirmed"
    ):
        imp = sorted(
            {
                f"{s['impedance_ohm']} ohm"
                for s in classes.values()
                if s.get("impedance_ohm")
            }
        )
        ctx.emit(
            "fab.impedance_unconfirmed",
            S.WARNING,
            f"impedance classes ({', '.join(imp)}) are declared but the stackup is not "
            "confirmed by the fab: widths and gaps are estimates",
            hint=(
                "get the fab's stackup/impedance table and set board.stackup_confirmed"
            ),
        )
    house = ctx.house
    if house is None:
        return
    if house.draft:
        ctx.emit(
            "fab.house_draft",
            S.INFO,
            f"house rules {house.selector} are not signed off (edaloop status draft): "
            "findings below are only as good as the package",
        )
    intent = ctx.constraints.get("layout_intent") or {}
    if not intent and not classes:
        ctx.emit(
            "fab.no_intent",
            S.INFO,
            "no layout_intent or net-class geometry "
            "declared; only the house floors are "
            "exported for the router",
        )

    def floor(check, what, value, limit, key):
        if value is not None and limit is not None and value < limit - 1e-6:
            ctx.emit(
                check,
                S.ERROR,
                f"{what} {value:g} mm is below the "
                f"{house.selector} minimum {limit:g} mm",
                cite=house.cite(key),
            )

    vias = intent.get("vias") or {}
    for kind, lim, dkey, rkey in (
        ("through", house.through, "drill.mech.min", "ring.mech.min"),
        ("micro", house.micro, "drill.laser.min", "ring.laser.min"),
    ):
        v = vias.get(kind)
        if not v:
            continue
        floor(
            f"fab.{kind}_drill",
            f"{kind} via drill",
            v.get("drill"),
            lim.get("drill"),
            dkey,
        )
        if v.get("pad") is not None and v.get("drill") is not None:
            ring = (v["pad"] - v["drill"]) / 2
            floor(
                f"fab.{kind}_ring",
                f"{kind} via ring ({v['pad']:g}/{v['drill']:g})",
                round(ring, 4),
                lim.get("ring"),
                rkey,
            )
    th = vias.get("through") or {}
    if board.get("thickness_mm") and th.get("drill") and house.through_aspect_max:
        ar = board["thickness_mm"] / th["drill"]
        if ar > house.through_aspect_max:
            ctx.emit(
                "fab.aspect_ratio",
                S.ERROR,
                "through-via aspect "
                f"{board['thickness_mm']:g}/{th['drill']:g} = {ar:.1f}:1 "
                f"exceeds {house.through_aspect_max:g}:1",
                cite=house.cite("drill.mech.aspect_ratio"),
            )
    mt = intent.get("min_track_mm") or {}
    floor(
        "fab.track_width",
        "outer track",
        mt.get("outer"),
        house.min_width_outer,
        "copper.outer.min_width",
    )
    floor(
        "fab.track_width",
        "inner track",
        mt.get("inner"),
        house.min_width_inner,
        "copper.inner.min_width",
    )
    ms = intent.get("min_space_mm")
    if isinstance(ms, dict):
        floor(
            "fab.spacing",
            "outer space",
            ms.get("outer"),
            house.min_space_outer,
            "copper.outer.min_space",
        )
        floor(
            "fab.spacing",
            "inner space",
            ms.get("inner"),
            house.min_space_inner,
            "copper.inner.min_space",
        )
    else:
        floor(
            "fab.spacing",
            "copper space (all layers)",
            ms,
            house.min_space_outer or house.min_space_inner,
            "copper.outer.min_space",
        )
    for cls, spec in classes.items():
        layer = spec.get("layer", "inner")
        lim = house.min_width_outer if layer == "outer" else house.min_width_inner
        floor(
            "fab.track_width",
            f"net class {cls} width ({layer})",
            spec.get("width_mm"),
            lim,
            f"copper.{layer}.min_width",
        )
        slim = house.min_space_outer if layer == "outer" else house.min_space_inner
        floor(
            "fab.spacing",
            f"net class {cls} pair gap ({layer})",
            spec.get("gap_mm"),
            slim,
            f"copper.{layer}.min_space",
        )
    vip = intent.get("via_in_pad") or {}
    if vip.get("signal"):
        if not vip.get("filled"):
            ctx.emit(
                "fab.via_in_pad",
                S.ERROR,
                "signal via-in-pad without fill and "
                "cap: unfilled vias in pads wick solder",
                hint=(
                    "dog-bone the escapes, or call out "
                    "IPC-4761 Type VII on the fab drawing"
                ),
            )
        elif (
            house.via_fill_min_drill
            and th.get("drill")
            and th["drill"] < house.via_fill_min_drill
        ):
            ctx.emit(
                "fab.via_fill_drill",
                S.ERROR,
                f"filled via-in-pad at {th['drill']:g} "
                "mm drill: the house fills only from "
                f"{house.via_fill_min_drill:g} mm",
                cite=house.cite("via.fill.min_drill"),
            )
