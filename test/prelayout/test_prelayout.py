"""Pre-layout checks: pure-model tests (no graph, no KiCad)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from atopile.prelayout.checks.power import voltage_from_name
from atopile.prelayout.checks.rf import alias_bands
from atopile.prelayout.constraints import Constraints
from atopile.prelayout.context import parse_farads, parse_ohms
from atopile.prelayout.footprint import Pad, compare_land, read_pads
from atopile.prelayout.houserules import HouseLimits
from atopile.prelayout.layout import build as build_layout
from atopile.prelayout.model import Design, Part, Pin
from atopile.prelayout.profiles import ProfileError, ProfileLibrary
from atopile.prelayout.runner import run_checks

# -- helpers ------------------------------------------------------------------


def part(d: Design, addr, mpn, prefix, pins, component="", footprint=""):
    p = d.add_part(
        Part(
            address=addr,
            manufacturer="Acme",
            mpn=mpn,
            footprint=footprint,
            designator_prefix=prefix,
            component=component,
        )
    )
    for num, name in pins.items():
        p.pins[str(num)] = Pin(str(num), [name])
    return p


def two(d, addr, comp, a, b, prefix=None):
    prefix = prefix or comp[0]
    part(d, addr, f"MPN-{comp}", prefix, {1: "a", 2: "b"}, component=f"x::{comp}")
    d.connect(a, (addr, "1"))
    d.connect(b, (addr, "2"))


def ids(ctx, severity=None):
    return sorted(
        f.check
        for f in ctx.report.findings
        if severity is None or f.severity == severity
    )


def run(d, profiles=(), constraints=None, house=None):
    lib = ProfileLibrary.from_dicts(list(profiles))
    c = Constraints.from_dict(constraints or {})
    return run_checks(d, c, profiles=lib, house=house, load_house=False)


LDO = {
    "mpn": "LDO1",
    "orderables": ["LDO1"],
    "pins": {
        "1": {"name": "IN", "role": "power_in"},
        "2": {"name": "EN", "role": "enable"},
        "3": {"name": "PG", "role": "power_good"},
        "4": {"name": "FB", "role": "feedback"},
        "5": {"name": "OUT", "role": "power_out"},
        "6": {"name": "GND", "role": "gnd"},
    },
    "regulator": {
        "type": "ldo",
        "vin": "IN",
        "vout": "OUT",
        "en": "EN",
        "pg": "PG",
        "fb": "FB",
        "vref_v": 0.8,
        "iout_max_a": 1.0,
        "min_cout_uf": 10,
    },
}

LOAD = {
    "mpn": "ADCX",
    "orderables": ["ADCX"],
    "pins": {
        "1": {"name": "AVDD", "role": "power_in"},
        "2": {"name": "DVDD", "role": "power_in"},
        "3": {"name": "GND", "role": "gnd"},
        "4": {"name": "INP", "role": "analog"},
        "5": {"name": "INM", "role": "analog"},
        "6": {"name": "NC", "role": "nc"},
    },
    "supplies": [
        {
            "pins": "AVDD",
            "voltage_v": [1.7, 1.9],
            "abs_max_v": 2.1,
            "current_a": 0.6,
            "decoupling_per_pin": 1,
        },
        {"pins": "DVDD", "voltage_v": [1.1, 1.3], "current_a": 0.2},
    ],
    "sequence": {"order": ["DVDD", "AVDD"], "cite": "9.2.5"},
    "diff_pairs": [["INP", "INM"]],
}


def ldo(d, addr, vin, en, pg, out, rtop="R10K", rbot="R10K", cout="C22u"):
    part(d, addr, "LDO1", "U", {1: "IN", 2: "EN", 3: "PG", 4: "FB", 5: "OUT", 6: "GND"})
    d.connect(vin, (addr, "1"))
    d.connect(en, (addr, "2"))
    d.connect(pg, (addr, "3"))
    d.connect(f"{addr}_FB", (addr, "4"))
    d.connect(out, (addr, "5"))
    d.connect("GND", (addr, "6"))
    two(d, f"{addr}_rt", rtop, out, f"{addr}_FB")
    two(d, f"{addr}_rb", rbot, f"{addr}_FB", "GND")
    two(d, f"{addr}_co", cout, out, "GND")
    two(d, f"{addr}_ci", "C10u", vin, "GND")


def power_design(sequenced: bool) -> Design:
    d = Design(name="t")
    # 0.8 * (1 + 10k/10k) = 1.6 V? use 12k5/10k -> 1.8 V and 5k/10k -> 1.2 V
    ldo(
        d,
        "u_a",
        "VIN_3V3",
        "SEQ" if sequenced else "VIN_3V3",
        "PG_A",
        "AVDD_1V8",
        rtop="R12K5",
    )
    ldo(
        d,
        "u_d",
        "VIN_3V3",
        "VIN_3V3",
        "SEQ" if sequenced else "PG_D",
        "DVDD_1V2",
        rtop="R5K0",
    )
    if sequenced:
        two(d, "r_pu", "R100K", "VIN_3V3", "SEQ")
    part(
        d,
        "adc",
        "ADCX",
        "U",
        {1: "AVDD", 2: "DVDD", 3: "GND", 4: "INP", 5: "INM", 6: "NC"},
    )
    d.connect("AVDD_1V8", ("adc", "1"))
    d.connect("DVDD_1V2", ("adc", "2"))
    d.connect("GND", ("adc", "3"))
    two(d, "c_avdd", "C100n", "AVDD_1V8", "GND")
    two(d, "c_dvdd", "C100n", "DVDD_1V2", "GND")
    part(d, "j", "CONN", "J", {1: "V", 2: "G", 3: "P", 4: "N"})
    d.connect("VIN_3V3", ("j", "1"))
    d.connect("GND", ("j", "2"))
    two(d, "c_p", "C100n", "ADC_IN_P", "J_P")
    two(d, "c_n", "C100n", "ADC_IN_N", "J_N")
    d.connect("J_P", ("j", "3"))
    d.connect("J_N", ("j", "4"))
    d.connect("ADC_IN_P", ("adc", "4"))
    d.connect("ADC_IN_N", ("adc", "5"))
    return d


# -- value parsing --------------------------------------------------------------


@pytest.mark.parametrize(
    "name,v",
    [
        ("ADC_AVDD_1V9", 1.9),
        ("P3V3_FMC", 3.3),
        ("FMC_SW_12V", 12.0),
        ("12P0V", 12.0),
        ("GND", None),
        ("LMK_SDIO", None),
        ("x.iovdd_1v15", 1.15),
    ],
)
def test_voltage_from_name(name, v):
    assert voltage_from_name(name) == v


@pytest.mark.parametrize(
    "comp,ohms",
    [
        ("R4K75", 4750),
        ("R49R9", 49.9),
        ("R100", 100),
        ("R1000402", 100),
        ("R10K", 1e4),
        ("R34K8", 34800),
    ],
)
def test_parse_ohms(comp, ohms):
    assert parse_ohms(Part("a", "", "", "", component=f"f::{comp}")) == pytest.approx(
        ohms
    )


@pytest.mark.parametrize(
    "comp,uf", [("C47u10V", 47), ("C100n0402", 0.1), ("C6n8", 0.0068), ("C22u25V", 22)]
)
def test_parse_farads(comp, uf):
    assert parse_farads(
        Part("a", "", "", "", component=f"f::{comp}")
    ) * 1e6 == pytest.approx(uf)


# -- footprints -----------------------------------------------------------------

LAND = {
    "1": (-1.27, -1.59),
    "2": (0, -1.59),
    "3": (1.27, -1.59),
    "4": (1.27, 1.59),
    "5": (0, 1.59),
    "6": (-1.27, 1.59),
}


def pads(points, w=0.76, h=1.65):
    return [Pad(n, "smd", x, y, w, h) for n, (x, y) in points.items()]


def test_land_matches_under_rotation():
    rotated = {n: (-y, x) for n, (x, y) in LAND.items()}
    res = compare_land(pads(rotated, 1.65, 0.76), LAND, (0.76, 1.65))
    assert res.ok, res.detail


def test_land_mirror_is_detected():
    mirrored = {n: (-x, y) for n, (x, y) in LAND.items()}
    res = compare_land(pads(mirrored), LAND, (0.76, 1.65))
    assert not res.ok and "mirror" in res.detail


def test_land_pad_size():
    res = compare_land(pads(LAND, 0.76, 1.15), LAND, (0.76, 1.65))
    assert not res.ok and "pad size" in res.detail


def test_read_pads(tmp_path: Path):
    f = tmp_path / "x.kicad_mod"
    f.write_text(
        '(footprint "x"\n'
        ' (pad "1" smd roundrect (at -1 0 90) (size 0.5 1.0) (layers "F.Cu"))\n'
        ' (pad "" np_thru_hole circle (at 0 0) (size 1 1))\n'
        ' (pad "EP" smd rect (at 0 1) (size 2 2) (layers "F.Cu")))\n'
    )
    ps = read_pads(f)
    assert [p.number for p in ps] == ["1", "", "EP"]
    assert (ps[0].w, ps[0].h) == (1.0, 0.5)  # rotated 90


# -- profiles -------------------------------------------------------------------


def test_profile_rejects_unknown_role(tmp_path):
    (tmp_path / "p.yaml").write_text(
        "schema: atopile.part-profile/1\nmpn: X\npins: {'1': {name: A, role: banana}}\n"
    )
    lib = ProfileLibrary.load([tmp_path])
    assert lib.errors and "banana" in lib.errors[0]


def test_profile_glob_and_family():
    lib = ProfileLibrary.from_dicts(
        [{"mpn": "TPS7A5201RPS*", "orderables": ["TPS7A5201RPSR"]}]
    )
    assert lib.find("TPS7A5201RPSR") is not None
    assert lib.find("TPS7A5201RGRR") is None
    assert lib.find_family("TPS7A5201RGRR") is not None
    with pytest.raises(ProfileError):
        lib.profiles[0].resolve_pins("NOPE")


# -- part and pin checks ------------------------------------------------------------

BALUN = {
    "mpn": "BAL-1",
    "orderables": ["BAL-1"],
    "pins": {
        "1": {"name": "NOT_USED", "role": "nc", "aliases": ["NC"]},
        "2": {"name": "PRIMARY", "role": "gnd"},
        "3": {"name": "SECONDARY", "role": "rf_out"},
        "4": {"name": "SECONDARY_DOT", "role": "rf_out"},
        "5": {"name": "GND", "role": "gnd"},
        "6": {"name": "PRIMARY_DOT", "role": "rf_in"},
    },
}


def balun_design(names: dict, wiring: dict) -> Design:
    d = Design()
    part(d, "t1", "BAL-1", "T", names)
    part(d, "j", "CONN", "J", {1: "a", 2: "b", 3: "c", 4: "g"})
    d.connect("GND", ("j", "4"))
    for num, net in wiring.items():
        d.connect(net, ("t1", str(num)))
    d.connect("RF", ("j", "1"))
    d.connect("OP", ("j", "2"))
    d.connect("ON", ("j", "3"))
    return d


def test_balun_wrong_pinout_is_caught():
    # Faulty wiring: input on pin 3, pin 5 open.
    d = balun_design(
        {1: "NC", 2: "PRI", 3: "PRI_DOT", 4: "SEC", 5: "CT", 6: "SEC_DOT"},
        {2: "GND", 3: "RF", 4: "ON", 6: "OP"},
    )
    ctx = run(d, [BALUN])
    got = {(f.check, f.pin) for f in ctx.report.findings}
    assert ("pinmap.name_mismatch", "3") in got
    assert ("pinmap.name_mismatch", "6") in got
    assert ("pin.gnd_not_grounded", "5") in got


def test_balun_right_pinout_is_clean():
    d = balun_design(
        {
            1: "NOT_USED",
            2: "PRIMARY",
            3: "SECONDARY",
            4: "SECONDARY_DOT",
            5: "GND",
            6: "PRIMARY_DOT",
        },
        {2: "GND", 5: "GND", 6: "RF", 3: "OP", 4: "ON"},
    )
    ctx = run(d, [BALUN])
    assert not [f for f in ctx.report.findings if f.check.startswith(("pin", "rule"))]


COUPLER = {
    "mpn": "CPL-1",
    "pins": {
        "1": {"name": "IN", "role": "rf_in"},
        "2": {"name": "GND", "role": "gnd"},
        "3": {"name": "CPL", "role": "rf_out"},
        "4": {"name": "TERM", "role": "passive"},
        "5": {"name": "ISO", "role": "nc"},
        "6": {"name": "OUT", "role": "rf_out"},
    },
    "rules": [{"pin": "TERM", "resistor_to": "gnd", "ohms": [47, 53], "cite": "pins"}],
}


@pytest.mark.parametrize("fixed", [False, True])
def test_coupler_termination(fixed):
    d = Design()
    part(
        d,
        "cp",
        "CPL-1",
        "CP",
        {1: "IN", 2: "GND", 3: "CPL", 4: "TERM", 5: "ISO", 6: "OUT"},
    )
    part(d, "j", "CONN", "J", {1: "a", 2: "b", 3: "c"})
    for n, net in {1: "A", 2: "GND", 3: "C", 6: "B"}.items():
        d.connect(net, ("cp", str(n)))
    d.connect("A", ("j", "1"))
    d.connect("B", ("j", "2"))
    d.connect("C", ("j", "3"))
    if fixed:
        d.connect("T", ("cp", "4"))
        two(d, "r", "R49R9", "T", "GND")
    else:
        d.connect("GND", ("cp", "4"))
        d.connect("T", ("cp", "5"))
        two(d, "r", "R49R9", "T", "GND")
    got = ids(run(d, [COUPLER]))
    if fixed:
        assert "rule.resistor_to" not in got and "pin.must_be_nc" not in got
    else:
        assert "rule.resistor_to" in got and "pin.must_be_nc" in got


def test_divider_rule():
    prof = dict(LDO, rules=[{"pin": "PG", "divider": {"top": "OUT", "bottom": "GND"}}])
    d = power_design(sequenced=False)
    two(d, "pg_b", "R10K", "PG_A", "GND")
    assert "rule.divider" in ids(run(d, [prof, LOAD]))
    two(d, "pg_t", "R71K5", "AVDD_1V8", "PG_A")
    # u_d has no divider on PG_D at all
    errs = [
        f for f in run(d, [prof, LOAD]).report.findings if f.check == "rule.divider"
    ]
    assert [f.part for f in errs] == ["u_d"]


def test_bom_checks():
    d = Design()
    part(d, "u1", "TBD", "U", {1: "A"})
    part(d, "u2", "TPS7A5201RGRR", "U", {1: "A"})
    part(d, "u3", "OLD1", "U", {1: "A"})
    lib = [
        {"mpn": "TPS7A5201RPS*", "orderables": ["TPS7A5201RPSR"], "pins": {"1": "A"}},
        {"mpn": "OLD1", "lifecycle": "obsolete", "pins": {"1": "A"}},
    ]
    ctx = run(d, lib)
    by = {f.part: f.check for f in ctx.report.findings if f.check.startswith("bom")}
    assert by == {
        "u1": "bom.mpn_missing",
        "u2": "bom.not_orderable",
        "u3": "bom.lifecycle",
    }


def test_footprint_checks(tmp_path):
    (tmp_path / "fp.kicad_mod").write_text(
        '(footprint "fp" (pad "1" smd rect (at 0 0) (size 1 1))'
        ' (pad "2" smd rect (at 1 0) (size 1 1)))'
    )
    d = Design()
    p = part(d, "u1", "X", "U", {1: "A", 3: "C"}, footprint="fp.kicad_mod")
    p.source_dir = tmp_path
    part(
        d, "u2", "Y", "U", {1: "A"}, footprint="missing.kicad_mod"
    ).source_dir = tmp_path
    got = {(f.check, f.part, f.pin) for f in run(d).report.findings}
    assert ("footprint.pin_without_pad", "u1", "3") in got
    assert ("footprint.pad_without_pin", "u1", None) in got
    assert ("footprint.missing", "u2", None) in got


def test_nc_by_name_and_enable_grounded():
    d = Design()
    part(d, "u", "LDO1", "U", {1: "IN", 2: "EN", 3: "PG", 4: "FB", 5: "OUT", 6: "GND"})
    d.connect("GND", ("u", "6"), ("u", "2"))
    got = ids(run(d, [LDO]))
    assert "pin.role_grounded" in got
    assert got.count("pin.floating") >= 3  # IN, FB, OUT


# -- power ----------------------------------------------------------------------


def test_rails_from_dividers_and_ranges():
    d = power_design(sequenced=True)
    ctx = run(d, [LDO, LOAD])
    assert ctx.rails["AVDD_1V8"]["voltage"] == pytest.approx(1.8)
    assert ctx.rails["DVDD_1V2"]["voltage"] == pytest.approx(1.2)
    assert "power.voltage_range" not in ids(ctx)
    # wrong divider: 1.6 V on a 1.8 V rail
    d = power_design(sequenced=True)
    for p in d.parts.values():
        if p.address == "u_a_rt":
            p.component = "x::R10K"
    ctx = run(d, [LDO, LOAD])
    got = ids(ctx)
    assert "power.vout_vs_name" in got and "power.voltage_range" in got


def test_step_down_only():
    d = power_design(sequenced=True)
    d.parts["u_a_rt"].component = "x::R50K"  # 0.8 * 6 = 4.8 V from 3.3 V
    got = ids(run(d, [LDO, LOAD], {"rails": {"VIN_3V3": {"voltage": 3.3}}}))
    assert "power.vout_above_vin" in got


def test_budget_output_cap_and_width():
    d = power_design(sequenced=True)
    d.parts["u_a_co"].component = "x::C4u7"
    load = dict(LOAD)
    load["supplies"] = [dict(LOAD["supplies"][0], current_a=1.5), LOAD["supplies"][1]]
    c = {
        "rails": {"VIN_3V3": {"voltage": 3.3, "budget_a": 1.0, "source": "external"}},
        "net_classes": {"PWR": {"width_mm": 0.1, "nets": ["AVDD_1V8"]}},
    }
    ctx = run(d, [LDO, load], c)
    got = ids(ctx)
    assert "power.regulator_current" in got  # 1.5 A on a 1 A LDO
    assert "power.budget" in got  # 1.7 A from a 1 A input
    assert "power.output_cap" in got  # 4.7 uF < 10 uF
    assert "power.trace_width" in got
    assert ctx.rails["VIN_3V3"]["current_a"] == pytest.approx(1.7)


def test_ldo_thermal_and_dropout():
    d = power_design(sequenced=True)
    load = dict(LOAD)
    load["supplies"] = [dict(LOAD["supplies"][0], current_a=1.5), LOAD["supplies"][1]]
    c = {"rails": {"VIN_3V3": {"voltage": 3.3, "source": "external"}}}
    plain = run(d, [LDO, load], c)
    assert "power.dropout_unknown" in ids(plain)
    assert "power.thermal_unknown" in ids(plain)  # 1.5 V x 1.5 A = 2.25 W
    assert plain.rails["AVDD_1V8"]["dissipation_w"] == pytest.approx(2.25, abs=0.05)

    hot = {**LDO, "regulator": {**LDO["regulator"], "theta_ja_c_per_w": 50}}
    ctx = run(d, [hot, load], c)
    assert "power.thermal" in ids(ctx)  # 60 C + 2.25 W x 50 C/W > 125 C
    assert ctx.rails["AVDD_1V8"]["tj_c"] > 125

    tight = {**LDO, "regulator": {**LDO["regulator"], "dropout_v": 1.6}}
    assert "power.dropout" in ids(run(d, [tight, load], c))
    # 1.6 V at 3 A scales to 0.8 V at 1.5 A: 1.5 V headroom is enough
    scaled = {
        **LDO,
        "regulator": {**LDO["regulator"], "dropout_v": 1.6, "dropout_at_a": 3.0},
    }
    ok = run(d, [scaled, load], c)
    assert "power.dropout" not in ids(ok)
    assert ok.rails["AVDD_1V8"]["dropout_margin_v"] == pytest.approx(0.7, abs=0.01)


def test_decoupling_missing():
    d = power_design(sequenced=True)
    del d.parts["c_avdd"]
    d.nets["AVDD_1V8"].pins = [m for m in d.nets["AVDD_1V8"].pins if m[0] != "c_avdd"]
    d.nets["GND"].pins = [m for m in d.nets["GND"].pins if m[0] != "c_avdd"]
    # the LDO output cap still decouples; per-pin demand is 1, one cap remains -> ok
    assert "power.no_decoupling" not in ids(run(d, [LDO, LOAD]))


# -- sequencing -----------------------------------------------------------------


def test_sequence_order_error_and_fix():
    bad = run(power_design(sequenced=False), [LDO, LOAD])
    assert "seq.order" in ids(bad)
    good = run(power_design(sequenced=True), [LDO, LOAD])
    assert "seq.order" not in ids(good)
    assert "u_a" in good.report.stats["enable_topology"]


def test_enable_may_float_when_datasheet_allows():
    import copy

    d = power_design(sequenced=False)
    d.nets["VIN_3V3"].pins.remove(("u_a", "2"))
    d.parts["u_a"].pins["2"].net = None
    strict = run(d, [LDO, LOAD])
    assert ("pin.floating", "u_a", "2") in {
        (f.check, f.part, f.pin) for f in strict.report.findings
    }
    lenient = copy.deepcopy(LDO)
    lenient["pins"]["2"] = {**lenient["pins"]["2"], "float_ok": True}
    ok = run(d, [lenient, LOAD])
    assert ("pin.floating", "u_a", "2") not in {
        (f.check, f.part, f.pin) for f in ok.report.findings
    }
    assert "internal pull-up" in ok.report.stats["enable_topology"]["u_a"]


def test_supervisor_gates():
    d = power_design(sequenced=False)
    sup = {
        "mpn": "SUP1",
        "pins": {
            "1": {"name": "VDD", "role": "power_in"},
            "2": {"name": "SENSE"},
            "3": {"name": "RESET", "role": "open_drain"},
            "4": {"name": "GND", "role": "gnd"},
        },
        "supervisor": {"sense": "SENSE", "out": "RESET"},
    }
    part(d, "s", "SUP1", "U", {1: "VDD", 2: "SENSE", 3: "RESET", 4: "GND"})
    d.connect("VIN_3V3", ("s", "1"))
    d.connect("GND", ("s", "4"))
    d.connect("SENSE_N", ("s", "2"))
    two(d, "rs_t", "R10K", "DVDD_1V2", "SENSE_N")
    two(d, "rs_b", "R10K", "SENSE_N", "GND")
    # move u_a's EN from VIN to the supervisor output
    d.nets["VIN_3V3"].pins.remove(("u_a", "2"))
    d.parts["u_a"].pins["2"].net = None
    d.connect("RST", ("u_a", "2"), ("s", "3"))
    ctx = run(d, [LDO, LOAD, sup])
    assert "seq.order" not in ids(ctx)
    assert "supervisor" in ctx.report.stats["enable_topology"]["u_a"]


# -- signals --------------------------------------------------------------------


def test_diff_pairs_and_classes():
    d = power_design(sequenced=True)
    c = {
        "net_classes": {
            "D100": {"impedance_ohm": 100, "diff": True, "nets": ["ADC_IN_*", "J_?"]}
        }
    }
    ctx = run(d, [LDO, LOAD], c)
    pairs = {(p["p"], p["n"]) for p in ctx.diff_pairs}
    assert ("ADC_IN_P", "ADC_IN_N") in pairs and ("J_P", "J_N") in pairs
    assert not {"diff.topology", "diff.class_mismatch", "diff.unclassified"} & set(
        ids(ctx)
    )
    assert "fab.impedance_unconfirmed" in ids(ctx)
    # swap the legs at the ADC
    d = power_design(sequenced=True)
    d.parts["adc"].pins["4"].net, d.parts["adc"].pins["5"].net = "ADC_IN_N", "ADC_IN_P"
    d.nets["ADC_IN_P"].pins = [("c_p", "1"), ("adc", "5")]
    d.nets["ADC_IN_N"].pins = [("c_n", "1"), ("adc", "4")]
    assert "diff.polarity" in ids(run(d, [LDO, LOAD], c))


def test_orphan_leg():
    d = power_design(sequenced=True)
    d.nets["ADC_IN_N"].pins.remove(("adc", "5"))
    d.parts["adc"].pins["5"].net = None
    assert "diff.orphan_leg" in ids(run(d, [LDO, LOAD]))


def test_waiver():
    d = power_design(sequenced=False)
    c = {"waive": [{"check": "seq.*", "note": "rails are sequenced by the FPGA"}]}
    ctx = run(d, [LDO, LOAD], c)
    assert "seq.order" not in ids(ctx) and ctx.report.waived


# -- fab ------------------------------------------------------------------------

HOUSE = HouseLimits(
    selector="examplefab/std/class2",
    min_width_outer=0.1,
    min_width_inner=0.09,
    min_space_outer=0.1,
    min_space_inner=0.09,
    through={"drill": 0.2, "ring": 0.1},
    micro={"drill": 0.1, "ring": 0.07},
    via_fill_min_drill=0.2,
    through_aspect_max=10.0,
)


def test_fab_intent_against_house():
    bad = {
        "board": {"thickness_mm": 1.6},
        "layout_intent": {
            "vias": {
                "through": {"drill": 0.15, "pad": 0.25},
                "micro": {"drill": 0.1, "pad": 0.2},
            },
            "min_track_mm": {"outer": 0.09, "inner": 0.1},
            "via_in_pad": {"signal": True, "filled": True},
        },
    }
    got = ids(run(Design(), constraints=bad, house=HOUSE))
    for check in (
        "fab.through_drill",
        "fab.through_ring",
        "fab.micro_ring",
        "fab.aspect_ratio",
        "fab.track_width",
        "fab.via_fill_drill",
    ):
        assert check in got, check
    good = {
        "board": {"thickness_mm": 1.6},
        "layout_intent": {
            "vias": {
                "through": {"drill": 0.2, "pad": 0.4},
                "micro": {"drill": 0.12, "pad": 0.28},
            },
            "min_track_mm": {"outer": 0.1, "inner": 0.09},
            "via_in_pad": {"signal": False},
        },
    }
    assert not [
        c
        for c in ids(run(Design(), constraints=good, house=HOUSE))
        if c.startswith("fab")
    ]


# -- rf -------------------------------------------------------------------------


def test_alias_bands():
    assert alias_bands((470, 608), 450, 900) == [(20, 158), (292, 430), (742, 880)]


LPF = {
    "mpn": "LPF-550",
    "pins": {
        "1": {"name": "IN", "role": "rf_in"},
        "2": {"name": "OUT", "role": "rf_out"},
        "3": {"name": "GND", "role": "gnd"},
    },
    "rf": {
        "type": "lowpass",
        "passband_mhz": [0, 550],
        "fc_3db_mhz": 605,
        "rejection_db": [[800, 20], [1050, 35]],
    },
}


def test_rf_band_and_alias():
    d = Design()
    part(d, "fl", "LPF-550", "FL", {1: "IN", 2: "OUT", 3: "GND"})
    part(d, "j", "CONN", "J", {1: "a", 2: "b", 3: "g"})
    d.connect("A", ("fl", "1"), ("j", "1"))
    d.connect("B", ("fl", "2"), ("j", "2"))
    d.connect("GND", ("fl", "3"), ("j", "3"))
    c = {
        "rf": {
            "band_mhz": [470, 608],
            "sample_rate_mhz": 450,
            "chains": [
                {
                    "name": "c",
                    "stages": ["fl"],
                    "alias_rejection_db": 40,
                    "alias_bands_mhz": [[675, 900]],
                }
            ],
        }
    }
    got = ids(run(d, [LPF], c))
    assert "rf.band_coverage" in got and "rf.alias_rejection" in got


# -- export ---------------------------------------------------------------------


def test_layout_constraints_export():
    d = power_design(sequenced=True)
    c = {
        "net_classes": {
            "D100": {
                "impedance_ohm": 100,
                "diff": True,
                "width_mm": 0.1,
                "gap_mm": 0.12,
                "max_skew_mm": 0.05,
                "nets": ["ADC_IN_*"],
            }
        },
        "length_groups": {"IN": {"nets": ["ADC_IN_*"], "max_delta_mm": 0.1}},
        "layout_intent": {"vias": {"through": {"drill": 0.2, "pad": 0.4}}},
    }
    ctx = run(d, [LDO, LOAD], c, house=HOUSE)
    out = build_layout(ctx)
    assert out["schema"] == "atopile.layout-constraints/1"
    assert out["net_classes"]["D100"]["members"] == ["ADC_IN_N", "ADC_IN_P"]
    pair = next(p for p in out["diff_pairs"] if p["p"] == "ADC_IN_P")
    assert pair["max_skew_mm"] == 0.05 and pair["class"] == "D100"
    assert out["length_groups"][0]["nets"] == ["ADC_IN_N", "ADC_IN_P"]
    rail = next(r for r in out["rails"] if r["net"] == "AVDD_1V8")
    assert rail["voltage"] == pytest.approx(1.8) and rail["min_width_mm"]["outer"] > 0
    kc = out["kicad"]["classes"][0]
    assert kc["via_drill"] == 0.2 and kc["clearance"] == 0.1
    assert {"netclass": "D100", "pattern": "ADC_IN_P"} in out["kicad"][
        "netclass_patterns"
    ]
    assert out["house"]["selector"] == "examplefab/std/class2"


def test_partial_profile_and_unnamed_pins():
    """Board-script netlists carry pad numbers only; profiles may list some pins."""
    prof = {
        "mpn": "PART9",
        "package": {"pads": [str(i) for i in range(1, 10)]},
        "pins": {"1": {"name": "VIN", "role": "power_in"}},
    }
    d = Design(name="t")
    part(d, "u", "PART9", "U", {1: "", 2: "", 10: ""})
    for pin in d.parts["u"].pins.values():
        pin.names = []
    d.connect("P3V3", ("u", "1"))
    hits = {(f.check, f.pin) for f in run(d, [prof]).report.findings}
    assert ("pinmap.unknown_pin", "2") not in hits  # pad 2 exists, just undescribed
    assert ("pinmap.unknown_pin", "10") in hits  # not a pad of the package
    assert not any(c == "pinmap.name_mismatch" for c, _ in hits)


def test_cli_on_builder_netlist(tmp_path):
    from atopile.prelayout.__main__ import main

    (tmp_path / "parts" / "profiles").mkdir(parents=True)
    import yaml

    (tmp_path / "parts" / "profiles" / "ldo.yaml").write_text(
        yaml.safe_dump({"schema": "atopile.part-profile/1", **LDO})
    )
    (tmp_path / "prelayout.yaml").write_text("schema: atopile.prelayout/1\n")
    netlist = {
        "name": "builder",
        "parts": {
            "U1": {
                "mpn": "LDO1",
                "prefix": "U",
                "pins": {
                    str(i): {"names": [n]}
                    for i, n in enumerate(["IN", "EN", "PG", "FB", "OUT", "GND"], 1)
                },
            },
            "C1": {
                "mpn": "C",
                "prefix": "C",
                "value": "1u",
                "pins": {"1": {}, "2": {}},
            },
        },
        "nets": {
            "VIN_3V3": ["U1.1", "U1.2"],
            "GND": ["U1.6", "C1.2", "U1.3"],
            "OUT_1V8": ["U1.5", "C1.1"],
        },
    }
    f = tmp_path / "net.json"
    f.write_text(json.dumps(netlist))
    rc = main([str(f), "--project", str(tmp_path)])
    rep = json.loads((tmp_path / "net.prelayout.json").read_text())
    checks = {x["check"] for x in rep["findings"]}
    assert rc == 1  # errors present: FB floating, PG grounded is a warning
    assert {"pin.floating", "seq.pg_grounded"} <= checks

    # geometry passed by the board script lands in the constraints it checks with
    netlist["constraints"] = {"layout_intent": {"min_space_mm": 0.09}}
    f.write_text(json.dumps(netlist))
    main([str(f), "--project", str(tmp_path)])
    lc = json.loads((tmp_path / "net.layout-constraints.json").read_text())
    assert lc["layout_intent"]["min_space_mm"] == 0.09
    assert (tmp_path / "net.layout-constraints.json").exists()


@pytest.mark.parametrize(
    "declared,datasheet,agree",
    [
        ("OUT0P", "CLKout0", True),
        ("OUT0N", "CLKout0*", True),
        ("BYP1", "LDObyp1", True),
        ("LD1", "Status_LD1", True),
        ("OSCOUTN", "OSCout*/CLKin2*", True),
        ("IN1P", "FBCLKin/CLKin1", True),
        ("OUT0N", "CLKout0", False),  # complement leg on the true pin
        ("SEC_DOT", "PRI_DOT", False),
        ("GND", "VIN", False),
    ],
)
def test_pin_name_agreement(declared, datasheet, agree):
    from atopile.prelayout.checks.parts import _names_agree

    assert _names_agree([declared], datasheet) is agree
