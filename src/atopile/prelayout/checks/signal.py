"""Net classes, differential pairs and length groups, declared before layout."""

from __future__ import annotations

import fnmatch
import re

from atopile.prelayout.constraints import net_matches
from atopile.prelayout.context import Ctx
from atopile.prelayout.report import Severity as S

_SUFFIXES = [
    (re.compile(r"^(.*?)(_?)P$", re.I), re.compile(r"^(.*?)(_?)[NM]$", re.I)),
    (re.compile(r"^(.*?)(_?)\+$"), re.compile(r"^(.*?)(_?)-$")),
]


def _leg(name: str) -> tuple[str, str] | None:
    """('stem', 'p'|'n') for a pair-looking leaf name."""
    leaf = name.split(".")[-1]
    m = re.match(r"^(.*?)[_]?(P|N|M|\+|-)$", leaf, re.I)
    if not m or not m.group(1):
        return None
    pol = m.group(2).upper()
    stem = name[: len(name) - len(leaf)] + m.group(1).rstrip("_").upper()
    return stem, "p" if pol in ("P", "+") else "n"


def assign_net_classes(ctx: Ctx) -> None:
    classes = ctx.constraints.get("net_classes") or {}
    for net_name, net in ctx.design.nets.items():
        hits = [
            c
            for c, spec in classes.items()
            if net_matches(net_name, net.aliases, spec.get("nets", []))
        ]
        if len(hits) > 1:
            ctx.emit(
                "netclass.conflict",
                S.ERROR,
                f"net matches several classes: {', '.join(hits)}",
                net=net_name,
            )
        if hits:
            ctx.net_class_of[net_name] = hits[0]
    for cls, spec in classes.items():
        if not any(c == cls for c in ctx.net_class_of.values()):
            ctx.emit(
                "netclass.empty",
                S.WARNING,
                f"net class {cls} matches no net (patterns {spec.get('nets')})",
            )


def find_diff_pairs(ctx: Ctx) -> list[dict]:
    cfg = ctx.constraints.get("diff_pairs") or {}
    pairs: dict[tuple[str, str], dict] = {}

    def add(p, n, why):
        if p == n or p is None or n is None:
            return
        key = (p, n)
        if (n, p) in pairs:
            return
        pairs.setdefault(key, {"p": p, "n": n, "source": why})

    # 1. datasheet: pin pairs in profiles
    for addr, prof in ctx.profile_of.items():
        part = ctx.design.parts[addr]
        for pp, nn in prof.raw.get("diff_pairs") or []:
            pp_pins = ctx.pins_by_profile_name(part, str(pp))
            nn_pins = ctx.pins_by_profile_name(part, str(nn))
            if not pp_pins or not nn_pins:
                continue
            pnet, nnet = pp_pins[0].net, nn_pins[0].net
            p_float, n_float = ctx.is_floating(pp_pins[0]), ctx.is_floating(nn_pins[0])
            if p_float != n_float:
                ctx.emit(
                    "diff.orphan_leg",
                    S.ERROR,
                    f"pair {pp}/{nn}: only the "
                    f"{'N' if p_float else 'P'} leg is connected",
                    part=addr,
                    pin=(pp_pins[0] if p_float else nn_pins[0]).number,
                    cite=prof.cite("pin functions"),
                )
                continue
            if p_float:
                continue
            add(pnet, nnet, f"{prof.name} {pp}/{nn}")
    # 2. names
    if cfg.get("auto", True):
        legs: dict[str, dict[str, str]] = {}
        for net_name, net in ctx.design.nets.items():
            if ctx.net_size(net_name) < 2:
                continue
            for name in [net_name, *net.aliases]:
                if (lg := _leg(name)) is not None:
                    legs.setdefault(lg[0], {}).setdefault(lg[1], net_name)
                    break
        for stem, d in legs.items():
            if "p" in d and "n" in d:
                add(d["p"], d["n"], f"net names ({stem.lower()}_p/_n)")
    for p, n in cfg.get("pairs") or []:
        add(p, n, "prelayout.yaml")
    ignore = cfg.get("ignore") or []
    out = [
        v
        for v in pairs.values()
        if not any(fnmatch.fnmatch(v["p"].lower(), g.lower()) for g in ignore)
    ]
    return out


def check_diff_pairs(ctx: Ctx) -> None:
    pairs = find_diff_pairs(ctx)

    # Polarity: a datasheet P pin should not land on a net named as the N leg.
    def leg_of(net: str | None) -> str | None:
        if not net or net not in ctx.design.nets:
            return None
        for name in [net, *ctx.design.nets[net].aliases]:
            if (lg := _leg(name)) is not None:
                return lg[1]
        return None

    for addr, prof in sorted(ctx.profile_of.items()):
        part = ctx.design.parts[addr]
        for pp, nn in prof.raw.get("diff_pairs") or []:
            ppins = ctx.pins_by_profile_name(part, str(pp))
            npins = ctx.pins_by_profile_name(part, str(nn))
            if not ppins or not npins:
                continue
            if leg_of(ppins[0].net) == "n" and leg_of(npins[0].net) == "p":
                ctx.emit(
                    "diff.polarity",
                    S.WARNING,
                    f"{pp}/{nn} are wired to "
                    f"{ppins[0].net}/{npins[0].net}: the pair is "
                    "inverted here",
                    part=addr,
                    pin=ppins[0].number,
                    hint=(
                        "intended inversions (absorbed in "
                        "firmware/calibration) can be waived"
                    ),
                )
    for pair in pairs:
        p, n = pair["p"], pair["n"]
        cls_p, cls_n = ctx.net_class_of.get(p), ctx.net_class_of.get(n)
        if cls_p != cls_n:
            ctx.emit(
                "diff.class_mismatch",
                S.ERROR,
                f"legs of pair {p}/{n} are in different "
                f"net classes ({cls_p} / {cls_n})",
                net=p,
            )
        pair["class"] = cls_p
        spec = (ctx.constraints.get("net_classes") or {}).get(cls_p or "", {})
        if (ctx.constraints.get("net_classes")) and not spec.get("diff"):
            ctx.emit(
                "diff.unclassified",
                S.WARNING,
                f"pair {p}/{n} ({pair['source']}) is not in a differential net class",
                net=p,
                hint="add a net class with diff: true and an impedance",
            )
        # Both legs should reach the same parts. Series parts (AC-coupling
        # caps, series resistors) are one per leg: compare those by MPN.
        parts_p = {a for a, _ in ctx.design.nets[p].pins}
        parts_n = {a for a, _ in ctx.design.nets[n].pins}
        only_p, only_n = parts_p - parts_n, parts_n - parts_p

        def mpns(addrs):
            return sorted(
                ctx.design.parts[a].mpn
                for a in addrs
                if len(ctx.design.parts[a].pins) == 2
            )

        series_ok = mpns(only_p) == mpns(only_n) and all(
            len(ctx.design.parts[a].pins) == 2 for a in only_p | only_n
        )
        if (only_p or only_n) and not series_ok:
            ctx.emit(
                "diff.topology",
                S.WARNING,
                f"legs of pair {p}/{n} reach different parts: only P "
                f"{sorted(only_p)}, only N {sorted(only_n)}",
                net=p,
            )
    ctx.diff_pairs = pairs
    ctx.report.stats["diff_pairs"] = len(pairs)


def run(ctx: Ctx) -> None:
    assign_net_classes(ctx)
    check_diff_pairs(ctx)
