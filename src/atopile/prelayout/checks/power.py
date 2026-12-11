"""Rails: voltage, supply ranges, decoupling, current budget, copper width,
enable/power-good topology and power-up order."""

from __future__ import annotations

import math
import re

from atopile.prelayout.context import Ctx, parse_farads, parse_ohms
from atopile.prelayout.report import Severity as S

_V_NAME = [
    re.compile(r"(?<![0-9.])(\d+)V(\d+)(?![0-9])", re.I),  # 1V9, P3V3
    re.compile(r"(?<![0-9.])(\d+)P(\d+)V(?![0-9])", re.I),  # 3P3V, 12P0V
    re.compile(r"(?<![0-9.A-Z])(\d+(?:\.\d+)?)V(?![0-9A-Z])", re.I),  # 12V, 5V
]


def voltage_from_name(name: str) -> float | None:
    leaf = name.split(".")[-1]
    for text in (leaf, name):
        for i, rx in enumerate(_V_NAME):
            if m := rx.search(text):
                if i < 2:
                    return float(f"{m.group(1)}.{m.group(2)}")
                return float(m.group(1))
    return None


def _as_range(v) -> tuple[float, float] | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v), float(v)
    if isinstance(v, dict):
        return float(v.get("min", -math.inf)), float(v.get("max", math.inf))
    return float(v[0]), float(v[1])


def _current(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, dict):
        return float(v.get("max", v.get("typ", 0.0)))
    return float(v)


# ---------------------------------------------------------------------------
# Regulators
# ---------------------------------------------------------------------------


class Reg:
    def __init__(self, ctx: Ctx, addr: str):
        self.addr = addr
        part = ctx.design.parts[addr]
        prof = ctx.profile_of[addr]
        self.prof = prof
        self.spec = prof.raw["regulator"]
        self.kind = self.spec.get("type", "ldo")

        def net(name):
            return ctx.net_of_named(part, name) if name else None

        self.vin = net(self.spec.get("vin", "VIN"))
        self.en = net(self.spec.get("en"))
        self.pg = net(self.spec.get("pg"))
        self.fb = net(self.spec.get("fb"))
        self.out = net(self.spec.get("vout")) if self.spec.get("vout") else None
        if self.out is None and self.spec.get("sw"):
            sw = net(self.spec["sw"])
            if sw:
                for ind, other in ctx.design.two_terminal_bridges(sw, "L"):
                    self.out = other
                    break
        self.voltage: float | None = None
        self.voltage_src = ""
        if self.out:
            if "vout_fixed_v" in self.spec:
                self.voltage = float(self.spec["vout_fixed_v"])
                self.voltage_src = f"fixed output of {prof.name}"
            elif self.spec.get("vout_set"):
                vs = self.spec["vout_set"]
                pin_net = net(vs["pin"])
                rs = (
                    [parse_ohms(r) for r in ctx.resistors_between(pin_net, None)]
                    if pin_net
                    else []
                )
                rs = [r for r in rs if r]
                if rs:
                    rset = 1 / sum(1 / r for r in rs)
                    self.voltage = float(vs["iset_a"]) * rset
                    self.voltage_src = (
                        f"{vs['iset_a'] * 1e6:g} uA x {rset:g} ohm "
                        f"on {vs['pin']} of {addr}"
                    )
            elif self.fb and "vref_v" in self.spec:
                top = ctx.resistor_path_ohms(self.fb, self.out)
                bots = [parse_ohms(r) for r in ctx.resistors_between(self.fb, None)]
                bots = [b for b in bots if b]
                if self.fb == self.out:
                    self.voltage = float(self.spec["vref_v"])
                    self.voltage_src = (
                        f"FB tied to output, vref {self.spec['vref_v']} V"
                    )
                elif top and bots and not math.isnan(top):
                    rbot = 1 / sum(1 / b for b in bots)
                    self.voltage = float(self.spec["vref_v"]) * (1 + top / rbot)
                    self.voltage_src = (
                        f"vref {self.spec['vref_v']} V x (1 + {top:g}/{rbot:g}) "
                        f"from {addr} FB divider"
                    )


def find_regulators(ctx: Ctx) -> dict[str, Reg]:
    return {
        addr: Reg(ctx, addr)
        for addr, prof in ctx.profile_of.items()
        if prof.raw.get("regulator")
    }


# ---------------------------------------------------------------------------


def resolve_rails(ctx: Ctx, regs: dict[str, Reg]) -> None:
    rails: dict[str, dict] = {}
    # Every net a power_in pin sits on is a rail; so is every regulator output
    # and every rail in prelayout.yaml.
    for addr, part in ctx.design.parts.items():
        prof = ctx.profile_of.get(addr)
        if not prof:
            continue
        for num, spec in prof.pins.items():
            if spec.role in ("power_in", "power_out") and num in part.pins:
                net = part.pins[num].net
                if net and not ctx.is_ground(net):
                    rails.setdefault(net, {})
    for reg in regs.values():
        if reg.out:
            r = rails.setdefault(reg.out, {})
            r["regulator"] = reg.addr
        if reg.vin:
            rails.setdefault(reg.vin, {})
    for net in ctx.constraints.get("rails") or {}:
        if net in ctx.design.nets:
            rails.setdefault(net, {})
    for net, r in rails.items():
        decl = ctx.constraints.rail(net) or {}
        name_v = voltage_from_name(net)
        for alias in ctx.design.nets[net].aliases if net in ctx.design.nets else []:
            name_v = name_v or voltage_from_name(alias)
        reg = regs.get(r.get("regulator", ""))
        if "voltage" in decl:
            r["voltage"], r["voltage_src"] = float(decl["voltage"]), "prelayout.yaml"
        elif reg and reg.voltage is not None:
            r["voltage"], r["voltage_src"] = reg.voltage, reg.voltage_src
        elif name_v is not None:
            r["voltage"], r["voltage_src"] = name_v, "net name"
        if reg and reg.voltage is not None and name_v is not None:
            if abs(reg.voltage - name_v) / name_v > 0.03:
                ctx.emit(
                    "power.vout_vs_name",
                    S.WARNING,
                    f"divider sets {reg.voltage:.3f} V but "
                    f"the net is named for {name_v:g} V",
                    part=reg.addr,
                    net=net,
                    cite=reg.voltage_src,
                )
        if decl.get("budget_a") is not None:
            r["budget_a"] = float(decl["budget_a"])
            r["budget_cite"] = decl.get("cite")
        r["external"] = decl.get("source") == "external"
    ctx.rails = rails


def check_supply_ranges(ctx: Ctx, regs: dict[str, Reg]) -> None:
    for addr, part in sorted(ctx.design.parts.items()):
        prof = ctx.profile_of.get(addr)
        if not prof:
            continue
        groups = list(prof.raw.get("supplies") or [])
        reg = regs.get(addr)
        if reg is not None and reg.spec.get("vin_range_v"):
            groups.append(
                {
                    "pins": reg.spec.get("vin", "VIN"),
                    "voltage_v": reg.spec["vin_range_v"],
                    "cite": reg.spec.get("cite"),
                    "_what": "input",
                }
            )
        for g in groups:
            rng = _as_range(g.get("voltage_v"))
            absmax = g.get("abs_max_v")
            for pin in (
                ctx.pins_by_profile_name(part, g["pins"])
                if isinstance(g["pins"], str)
                else [p for n in g["pins"] for p in ctx.pins_by_profile_name(part, n)]
            ):
                net = pin.net
                if not net or ctx.is_floating(pin):
                    continue  # reported by pin.floating
                rail = ctx.rails.get(net, {})
                v = rail.get("voltage")
                if v is None:
                    ctx.emit(
                        "power.voltage_unknown",
                        S.WARNING,
                        f"rail {net} has no known voltage; {g['pins']} range "
                        f"{rng} cannot be checked",
                        part=addr,
                        pin=pin.number,
                        net=net,
                        hint=(
                            "name the net for its voltage or "
                            "add it to prelayout.yaml rails"
                        ),
                    )
                    continue
                if absmax is not None and v > float(absmax):
                    sev, what = S.ERROR, f"above the absolute maximum {absmax} V"
                elif rng and not (rng[0] <= v <= rng[1]):
                    sev, what = (
                        S.ERROR,
                        f"outside the recommended {rng[0]:g}-{rng[1]:g} V",
                    )
                else:
                    continue
                ctx.emit(
                    "power.voltage_range",
                    sev,
                    f"{g['pins']} {g.get('_what', 'supply')} on {net} = {v:.3f} V "
                    f"({rail.get('voltage_src')}) is {what}",
                    part=addr,
                    pin=pin.number,
                    net=net,
                    cite=prof.cite(g.get("cite")),
                )
        if reg is not None and reg.kind in ("buck", "ldo") and reg.vin and reg.out:
            vin = ctx.rails.get(reg.vin, {}).get("voltage")
            vout = ctx.rails.get(reg.out, {}).get("voltage")
            if vin is not None and vout is not None and vout >= vin:
                ctx.emit(
                    "power.vout_above_vin",
                    S.ERROR,
                    f"{reg.prof.name} ({reg.kind}) is set to {vout:.3f} V "
                    f"but is fed {vin:.3f} V from {reg.vin}: it can only step down",
                    part=addr,
                    net=reg.out,
                    cite=ctx.rails.get(reg.out, {}).get("voltage_src"),
                )
        if reg is not None and reg.kind == "ldo" and reg.vin and reg.out:
            vin = ctx.rails.get(reg.vin, {}).get("voltage")
            vout = ctx.rails.get(reg.out, {}).get("voltage")
            drop = reg.spec.get("dropout_v")
            if drop is None and vin is not None and vout is not None:
                ctx.emit(
                    "power.dropout_unknown",
                    S.INFO,
                    f"headroom {vin - vout:.3f} V ({reg.vin} -> {reg.out}) is "
                    f"unchecked: the {reg.prof.name} profile has no dropout_v",
                    part=addr,
                    net=reg.out,
                )
            if (
                vin is not None
                and vout is not None
                and drop is not None
                and reg.spec.get("dropout_at_a") is None  # load-scaled: check_budget
                and vin - vout < float(drop)
            ):
                ctx.emit(
                    "power.dropout",
                    S.ERROR,
                    f"headroom {vin - vout:.3f} V ({reg.vin} "
                    f"{vin:.3f} V -> {vout:.3f} V) "
                    f"is below the {drop} V dropout",
                    part=addr,
                    net=reg.out,
                    cite=prof.cite(reg.spec.get("cite")),
                )


def check_output_caps(ctx: Ctx, regs: dict[str, Reg]) -> None:
    for addr, reg in sorted(regs.items()):
        need = reg.spec.get("min_cout_uf")
        if need is None or not reg.out:
            continue
        caps = ctx.caps_to_ground(reg.out)
        vals = [parse_farads(c) for c in caps]
        known = sum(v for v in vals if v) * 1e6
        unknown = sum(1 for v in vals if not v)
        if known < float(need) and not unknown:
            ctx.emit(
                "power.output_cap",
                S.ERROR,
                f"{known:g} uF on {reg.out}; {reg.prof.name} needs at least {need} uF "
                "on its output for stability",
                part=addr,
                net=reg.out,
                cite=reg.prof.cite(reg.spec.get("cout_cite") or reg.spec.get("cite")),
            )


def check_decoupling(ctx: Ctx) -> None:
    need: dict[str, list[tuple[str, int, str]]] = {}
    for addr, part in ctx.design.parts.items():
        prof = ctx.profile_of.get(addr)
        if not prof:
            continue
        for g in prof.raw.get("supplies") or []:
            per_pin = g.get("decoupling_per_pin")
            names = g["pins"] if isinstance(g["pins"], list) else [g["pins"]]
            pins = [p for n in names for p in ctx.pins_by_profile_name(part, n)]
            for pin in pins:
                if pin.net and not ctx.is_floating(pin):
                    need.setdefault(pin.net, []).append(
                        (
                            addr,
                            int(per_pin or 0),
                            prof.cite(g.get("decoupling_cite") or g.get("cite")),
                        )
                    )
        for num, spec in prof.pins.items():
            if spec.role == "power_in" and num in part.pins:
                pin = part.pins[num]
                if pin.net and not ctx.is_floating(pin) and not ctx.is_ground(pin.net):
                    need.setdefault(pin.net, [])
    for net, reqs in sorted(need.items()):
        caps = ctx.caps_to_ground(net)
        required = sum(n for _, n, _ in reqs)
        if not caps:
            ctx.emit(
                "power.no_decoupling",
                S.ERROR if required else S.WARNING,
                f"supply rail has no capacitor to ground ({len(reqs)} supply pins)",
                net=net,
                cite=reqs[0][2] if required else None,
            )
        elif len(caps) < required:
            parts = sorted({a for a, n, _ in reqs if n})
            ctx.emit(
                "power.decoupling_count",
                S.WARNING,
                f"{len(caps)} capacitors to ground, the datasheets ask for {required} "
                f"(one per supply pin of {', '.join(parts)})",
                net=net,
                cite=next(c for _, n, c in reqs if n),
            )


# ---------------------------------------------------------------------------
# Budget and copper
# ---------------------------------------------------------------------------


def _ipc2221_width_mm(
    current_a: float, copper_oz: float, external: bool, dt_c: float
) -> float:
    k = 0.048 if external else 0.024
    area_mil2 = (current_a / (k * dt_c**0.44)) ** (1 / 0.725)
    thick_mil = 1.378 * copper_oz
    return area_mil2 / thick_mil * 0.0254


def _check_scaled_dropout(ctx: Ctx, reg: Reg, net: str, iout: float) -> None:
    """LDO dropout given at a test current (`dropout_v` at `dropout_at_a`), scaled
    linearly to the rail's load, as for a pass FET in its resistive region."""
    at = reg.spec.get("dropout_at_a")
    drop = reg.spec.get("dropout_v")
    if reg.kind != "ldo" or at is None or drop is None:
        return
    vin = ctx.rails.get(reg.vin or "", {}).get("voltage")
    vout = ctx.rails.get(net, {}).get("voltage")
    if vin is None or vout is None:
        return
    need = float(drop) * min(1.0, iout / float(at))
    head = vin - vout
    ctx.rails[net]["dropout_margin_v"] = round(head - need, 3)
    if head < need:
        sev = S.ERROR
    elif head < need + 0.05:
        sev = S.WARNING
    else:
        return
    ctx.emit(
        "power.dropout",
        sev,
        f"headroom {head:.3f} V ({reg.vin} {vin:.3f} V -> {vout:.3f} V) against "
        f"{need:.3f} V dropout at {iout:.3f} A ({drop} V at {at:g} A, scaled)",
        part=reg.addr,
        net=net,
        cite=reg.prof.cite(reg.spec.get("cite")),
    )


def _check_thermal(ctx: Ctx, reg: Reg, net: str, iout: float, board: dict) -> None:
    """Junction temperature from the regulator's loss and the profile's theta-JA."""
    vin = ctx.rails.get(reg.vin or "", {}).get("voltage")
    vout = ctx.rails.get(net, {}).get("voltage")
    if vin is None or vout is None:
        return
    if reg.kind == "ldo":
        loss = max(vin - vout, 0.0) * iout
        basis = f"({vin:.2f} - {vout:.2f}) V x {iout:.3f} A"
    else:
        eff = float(reg.spec.get("efficiency", 0.85))
        loss = vout * iout * (1 / eff - 1)
        basis = f"{vout:.2f} V x {iout:.3f} A x (1/{eff:g} - 1)"
    ctx.rails[net]["dissipation_w"] = round(loss, 3)
    theta = reg.spec.get("theta_ja_c_per_w")
    if theta is None:
        if loss > 0.5:
            ctx.emit(
                "power.thermal_unknown",
                S.INFO,
                f"{reg.prof.name} dissipates {loss:.2f} W ({basis}); its profile has "
                "no theta_ja_c_per_w, so the junction temperature is unchecked",
                part=reg.addr,
                net=net,
            )
        return
    ambient = float(board.get("ambient_c", 60.0))
    tj_max = float(reg.spec.get("tj_max_c", 125.0))
    tj = ambient + loss * float(theta)
    ctx.rails[net]["tj_c"] = round(tj, 1)
    if tj > tj_max:
        sev = S.ERROR
    elif tj > tj_max - 15:
        sev = S.WARNING
    else:
        return
    ctx.emit(
        "power.thermal",
        sev,
        f"{reg.prof.name} junction reaches {tj:.0f} C ({loss:.2f} W x {theta:g} C/W "
        f"+ {ambient:g} C ambient; limit {tj_max:g} C)",
        part=reg.addr,
        net=net,
        cite=reg.prof.cite(reg.spec.get("cite")),
        hint="spread copper under the thermal pad, lower the input, or split the load",
    )


def check_budget(ctx: Ctx, regs: dict[str, Reg]) -> None:
    loads: dict[str, float] = {}
    missing: list[str] = []
    for addr, part in ctx.design.parts.items():
        prof = ctx.profile_of.get(addr)
        if not prof or prof.raw.get("regulator"):
            continue
        for g in prof.raw.get("supplies") or []:
            names = g["pins"] if isinstance(g["pins"], list) else [g["pins"]]
            nets = {
                p.net for n in names for p in ctx.pins_by_profile_name(part, n) if p.net
            }
            i = _current(g.get("current_a"))
            if i is None:
                declared = {ld["net"] for ld in ctx.constraints.get("loads") or []}
                if not nets <= declared:
                    missing.append(f"{addr}:{g['pins']}")
                continue
            for net in nets:
                loads[net] = loads.get(net, 0.0) + i / max(len(nets), 1)
    for ld in ctx.constraints.get("loads") or []:
        loads[ld["net"]] = loads.get(ld["net"], 0.0) + float(ld["current_a"])

    by_out = {r.out: r for r in regs.values() if r.out}
    memo: dict[str, float] = {}

    def rail_current(net: str, stack=()) -> float:
        if net in memo:
            return memo[net]
        if net in stack:
            return 0.0
        total = loads.get(net, 0.0)
        for reg in regs.values():
            if reg.vin == net and reg.out and reg.out != net:
                iout = rail_current(reg.out, (*stack, net))
                if reg.kind == "ldo":
                    total += iout
                else:
                    vin = ctx.rails.get(net, {}).get("voltage")
                    vout = ctx.rails.get(reg.out, {}).get("voltage")
                    eff = float(reg.spec.get("efficiency", 0.85))
                    if vin and vout:
                        total += vout * iout / (vin * eff)
                    else:
                        total += iout
        memo[net] = total
        return total

    board = ctx.constraints.get("board") or {}
    cu = board.get("copper_oz") or {}
    cu_out, cu_in = float(cu.get("outer", 1.0)), float(cu.get("inner", 0.5))
    dt = float(board.get("trace_temp_rise_c", 10.0))
    for net, rail in ctx.rails.items():
        i = rail_current(net)
        rail["current_a"] = round(i, 4)
        if i > 0:
            rail["min_width_mm"] = {
                "outer": round(_ipc2221_width_mm(i, cu_out, True, dt), 3),
                "inner": round(_ipc2221_width_mm(i, cu_in, False, dt), 3),
                "basis": f"IPC-2221, {dt:g} C rise, {cu_out:g}/{cu_in:g} oz",
            }
        reg = by_out.get(net)
        if reg is not None and reg.spec.get("iout_max_a") is not None:
            lim = float(reg.spec["iout_max_a"])
            if i > lim:
                ctx.emit(
                    "power.regulator_current",
                    S.ERROR,
                    f"{net} draws {i:.3f} A, above the "
                    f"{lim:g} A rating of {reg.prof.name}",
                    part=reg.addr,
                    net=net,
                    cite=reg.prof.cite(reg.spec.get("cite")),
                )
            elif i > 0.8 * lim:
                ctx.emit(
                    "power.regulator_margin",
                    S.WARNING,
                    f"{net} draws {i:.3f} A, {100 * i / lim:.0f}% "
                    f"of the {lim:g} A rating",
                    part=reg.addr,
                    net=net,
                )
        if reg is not None and i > 0:
            _check_thermal(ctx, reg, net, i, board)
            _check_scaled_dropout(ctx, reg, net, i)
        if rail.get("budget_a") is not None and i > rail["budget_a"]:
            ctx.emit(
                "power.budget",
                S.ERROR,
                f"{net} draws {i:.3f} A, above its {rail['budget_a']:g} A budget",
                net=net,
                cite=rail.get("budget_cite"),
            )
        # declared copper narrower than the current needs
        cls = ctx.net_class_of.get(net)
        spec = (ctx.constraints.get("net_classes") or {}).get(cls or "", {})
        w = spec.get("width_mm")
        if w is not None and i > 0 and w < rail["min_width_mm"]["outer"]:
            ctx.emit(
                "power.trace_width",
                S.ERROR,
                f"net class {cls} width {w} mm is narrower than the "
                f"{rail['min_width_mm']['outer']} mm {i:.2f} A needs on outer copper",
                net=net,
                cite=rail["min_width_mm"]["basis"],
            )
    ctx.report.stats["load_current_unknown"] = sorted(missing)
    if missing:
        ctx.emit(
            "power.budget_incomplete",
            S.INFO,
            f"{len(missing)} supply groups have no current in their profile; "
            "rail currents are lower bounds",
        )


# ---------------------------------------------------------------------------
# Sequencing
# ---------------------------------------------------------------------------


def _supervisors(ctx: Ctx):
    out = {}
    for addr, prof in ctx.profile_of.items():
        sup = prof.raw.get("supervisor")
        if not sup:
            continue
        part = ctx.design.parts[addr]
        out[addr] = {
            "out": ctx.net_of_named(part, sup.get("out", "RESET")),
            "sense": ctx.net_of_named(part, sup.get("sense", "SENSE")),
        }
    return out


def _en_float_ok(reg: Reg) -> bool:
    name = reg.spec.get("en")
    pins = reg.prof.pins_named(name) if name else []
    return bool(pins) and all(p.float_ok for p in pins)


def check_sequencing(ctx: Ctx, regs: dict[str, Reg]) -> None:
    sups = _supervisors(ctx)
    pg_nets = {r.pg: r for r in regs.values() if r.pg}
    by_out = {r.out: r for r in regs.values() if r.out}

    def sensed_rail(sense_net: str | None) -> str | None:
        if not sense_net:
            return None
        if sense_net in ctx.rails:
            return sense_net
        for rail in ctx.rails:
            if ctx.resistor_path_ohms(sense_net, rail, max_hops=2) is not None:
                return rail
        return None

    gates: dict[str, set[str]] = {}  # regulator -> rails known up before it starts
    describe: dict[str, str] = {}
    for addr, reg in sorted(regs.items()):
        g: set[str] = set()
        if reg.vin:
            g.add(reg.vin)
        en = reg.en
        cite = reg.prof.cite(reg.spec.get("cite"))
        if reg.pg and ctx.is_ground(reg.pg):
            ctx.emit(
                "seq.pg_grounded",
                S.WARNING,
                f"power-good of {reg.prof.name} is tied to ground: it can't gate the "
                "next rail and the output's state is invisible",
                part=addr,
                net=reg.pg,
                cite=cite,
            )
        en_open = en is None or not [
            a for a, _ in ctx.design.nets[en].pins if a != addr
        ]
        if en_open and _en_float_ok(reg):
            # Datasheet: an open EN enables the part, so it starts with its input.
            describe[addr] = "EN open (enabled by internal pull-up)"
        elif en is None:
            describe[addr] = "EN unconnected"
        elif en in ctx.rails or en == reg.vin:
            describe[addr] = f"EN tied to rail {en} (starts with its input)"
        elif en in pg_nets and pg_nets[en].addr != addr:
            src = pg_nets[en]
            describe[addr] = f"EN from power-good of {src.addr}"
            if src.out:
                g.add(src.out)
        else:
            via = [s for s, d in sups.items() if d["out"] == en]
            if via:
                rail = sensed_rail(sups[via[0]]["sense"])
                describe[addr] = f"EN from supervisor {via[0]} sensing {rail}"
                if rail:
                    g.add(rail)
            else:
                drivers = (
                    [f"{a}.{n}" for a, n in ctx.design.nets[en].pins if a != addr]
                    if en in ctx.design.nets
                    else []
                )
                describe[addr] = f"EN on {en} ({', '.join(drivers) or 'no driver'})"
        gates[addr] = g

    def before(addr: str, seen=()) -> set[str]:
        out = set(gates.get(addr, set()))
        for rail in list(out):
            src = by_out.get(rail)
            if src and src.addr not in seen and src.addr != addr:
                out |= before(src.addr, (*seen, addr))
        return out

    ctx.report.stats["enable_topology"] = describe
    for addr, part in sorted(ctx.design.parts.items()):
        prof = ctx.profile_of.get(addr)
        seq = prof.raw.get("sequence") if prof else None
        if not seq:
            continue
        order = [g if isinstance(g, list) else [g] for g in seq["order"]]
        rails_of = [
            sorted(
                {p.net for n in grp for p in ctx.pins_by_profile_name(part, n) if p.net}
            )
            for grp in order
        ]
        for i in range(len(order) - 1):
            for later in rails_of[i + 1]:
                reg = by_out.get(later)
                if reg is None:
                    ctx.emit(
                        "seq.unverifiable",
                        S.INFO,
                        f"{later} has no regulator in this design; order vs "
                        f"{'/'.join(order[i])} not checked",
                        part=addr,
                        net=later,
                    )
                    continue
                known = before(reg.addr)
                for earlier in rails_of[i]:
                    if earlier == later or earlier in known:
                        continue
                    ctx.emit(
                        "seq.order",
                        S.ERROR,
                        f"{'/'.join(order[i + 1])} ({later}) must come up after "
                        f"{'/'.join(order[i])} ({earlier}), "
                        f"but {reg.addr} is not gated "
                        f"by it: {describe.get(reg.addr)}",
                        part=addr,
                        net=later,
                        cite=prof.cite(seq.get("cite")),
                        hint=(
                            "chain the earlier rail's power-good "
                            "(or a supervisor on it) to this regulator's enable"
                        ),
                    )


def run(ctx: Ctx) -> None:
    regs = find_regulators(ctx)
    resolve_rails(ctx, regs)
    check_supply_ranges(ctx, regs)
    check_output_caps(ctx, regs)
    check_decoupling(ctx)
    check_budget(ctx, regs)
    check_sequencing(ctx, regs)
