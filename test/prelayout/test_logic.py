"""Driver contention, logic levels and symbol pins."""

from __future__ import annotations

from pathlib import Path

from atopile.prelayout.model import Design

from .test_prelayout import ids, part, run, two

MCU18 = {
    "mpn": "MCU18",
    "pins": {
        "1": {"name": "VDDIO", "role": "power_in"},
        "2": {"name": "GND", "role": "gnd"},
        "3": {"name": "TX", "role": "output"},
        "4": {"name": "RX", "role": "input"},
        "5": {"name": "D0", "role": "bidir", "tristate": True},
    },
    "logic": {
        "supply": "VDDIO",
        "vih_frac": 0.7,
        "vil_frac": 0.3,
        "voh_frac": 0.9,
        "vol_v": 0.2,
        "max_over_supply_v": 0.3,
    },
}
MCU33 = {**MCU18, "mpn": "MCU33"}
SUP = {
    "mpn": "SUP",
    "pins": {
        "1": {"name": "VDD", "role": "power_in"},
        "2": {"name": "GND", "role": "gnd"},
        "3": {"name": "RESET_N", "role": "open_drain"},
    },
}
PINS = {1: "VDDIO", 2: "GND", 3: "TX", 4: "RX", 5: "D0"}


def _pair(rail_a="VCC_1V8", rail_b="VCC_1V8"):
    d = Design(name="t")
    part(d, "a", "MCU18", "U", PINS)
    part(d, "b", "MCU33" if rail_b != rail_a else "MCU18", "U", PINS)
    for p, rail in (("a", rail_a), ("b", rail_b)):
        d.connect(rail, (p, "1"))
        d.connect("GND", (p, "2"))
    return d


def test_two_push_pull_outputs_contend():
    d = _pair()
    d.connect("LINK", ("a", "3"), ("b", "3"))
    d.connect("BUS", ("a", "5"), ("b", "5"))  # tri-state bus: fine
    assert "net.contention" in ids(run(d, [MCU18]))
    ctx = run(d, [MCU18])
    assert [f.net for f in ctx.report.findings if f.check == "net.contention"] == [
        "LINK"
    ]


def test_output_to_ground_and_open_drain_fight():
    d = _pair()
    d.connect("GND", ("a", "3"))
    part(d, "sup", "SUP", "U", {1: "VDD", 2: "GND", 3: "RESET_N"})
    d.connect("VCC_1V8", ("sup", "1"))
    d.connect("GND", ("sup", "2"))
    d.connect("RST", ("sup", "3"), ("b", "3"))
    got = ids(run(d, [MCU18, SUP]))
    assert "net.output_grounded" in got
    assert "net.open_drain_vs_push_pull" in got


def test_logic_levels_across_rails():
    d = _pair("VCC_1V8", "VCC_3V3")
    d.connect("UP", ("b", "3"), ("a", "4"))  # 3.3 V output into a 1.8 V input
    d.connect("DOWN", ("a", "3"), ("b", "4"))  # 1.62 V high into a 3.3 V input
    ctx = run(d, [MCU18, MCU33])
    got = {(f.check, f.net) for f in ctx.report.findings}
    assert ("logic.overvoltage", "UP") in got
    assert ("logic.high_too_low", "DOWN") in got
    assert ("logic.overvoltage", "DOWN") not in got


def test_open_drain_pulled_to_a_safe_rail():
    d = _pair()
    part(d, "sup", "SUP", "U", {1: "VDD", 2: "GND", 3: "RESET_N"})
    d.connect("VCC_3V3", ("sup", "1"))
    d.connect("GND", ("sup", "2"))
    d.connect("RST", ("sup", "3"), ("a", "4"))
    two(d, "r1", "R", "RST", "VCC_1V8")
    assert not {c for c in ids(run(d, [MCU18, SUP])) if c.startswith("logic.")}
    d2 = _pair()
    part(d2, "sup", "SUP", "U", {1: "VDD", 2: "GND", 3: "RESET_N"})
    d2.connect("VCC_3V3", ("sup", "1"))
    d2.connect("GND", ("sup", "2"))
    d2.connect("RST", ("sup", "3"), ("a", "4"))
    two(d2, "r1", "R", "RST", "VCC_3V3")
    assert "logic.overvoltage" in ids(run(d2, [MCU18, SUP]))


def test_symbol_pins(tmp_path: Path):
    sym = tmp_path / "X.kicad_sym"
    sym.write_text(
        '(kicad_symbol_lib (symbol "X"\n'
        '  (pin power_in line (at 0 0 0) (length 2.54) (name "VIN" (effects)) '
        '(number "1" (effects)))\n'
        '  (pin output line (at 0 0 0) (length 2.54) (name "OUT" (effects)) '
        '(number "2" (effects)))\n'
        '  (pin no_connect line (at 0 0 0) (length 2.54) (name "NC" (effects)) '
        '(number "4" (effects)))\n'
        '  (pin passive line (at 0 0 0) (length 2.54) (name "SPARE" (effects)) '
        '(number "5" (effects)))))\n'
    )
    d = Design(name="t")
    p = part(d, "u", "X", "U", {1: "VIN", 2: "EN", 3: "GND", 4: "NC"})
    p.symbol, p.source_dir = "X.kicad_sym", tmp_path
    part(d, "v", "Y", "U", {1: "a", 2: "b", 3: "c", 4: "d"})
    for n in "1234":
        d.connect(f"N{n}", ("u", n), ("v", n))
    got = ids(run(d))
    assert "symbol.pin_missing" in got  # pin 3 never reaches the schematic
    assert "symbol.name_mismatch" in got  # OUT vs EN
    assert "symbol.nc_connected" in got
    assert "symbol.pin_extra" in got  # 5


def test_logic_domain_at_a_connector():
    d = _pair("VCC_3V3", "VCC_3V3")
    part(d, "j1", "CONN", "J", {1: "x"})
    d.connect("FPGA_LOCK_1V8", ("a", "3"), ("j1", "1"))
    cons = {
        "logic_domains": [
            {
                "name": "FPGA bank",
                "nets": ["*_1V8"],
                "supply_v": 1.8,
                "vih_v": 1.17,
                "abs_max_v": 2.0,
            }
        ]
    }
    ctx = run(d, [MCU18], constraints=cons)
    hits = [f for f in ctx.report.findings if f.check == "logic.overvoltage"]
    assert hits and hits[0].part == "a" and "FPGA bank" in hits[0].message


def test_logic_domain_by_connector_pin():
    d = _pair("VCC_3V3", "VCC_3V3")
    part(d, "j1", "CONN", "J", {1: "lock_1v8", 2: "other"})
    d.connect("LOCK", ("a", "3"), ("j1", "1"))
    d.connect("OTHER", ("b", "3"), ("j1", "2"))
    dom = {"name": "bank", "parts": ["j1"], "pin_names": ["*_1v8"], "abs_max_v": 2.0}
    ctx = run(d, [MCU18], constraints={"logic_domains": [dom]})
    assert [f.net for f in ctx.report.findings if f.check == "logic.overvoltage"] == [
        "LOCK"
    ]
