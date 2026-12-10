"""End to end: compile the review_r3 fixture with `ato build -t prelayout` and
check that the 2026-12-09 review findings are reported for the "before" design
and gone in the "after" design."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "review_r3"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> dict[str, dict]:
    proj = tmp_path_factory.mktemp("review_r3") / "proj"
    shutil.copytree(FIXTURE, proj)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO / "src"), str(REPO), env.get("PYTHONPATH", "")]
    )
    env.setdefault("ZIG_NORECOMPILE", "1")
    env["CI"] = "1"
    env["FBRK_LOG_DIR"] = str(proj / ".logs")
    out = {}
    for build in ("before", "after"):
        res = subprocess.run(
            [
                sys.executable,
                "-m",
                "atopile",
                "build",
                "-b",
                build,
                "-t",
                "prelayout",
                "-x",
                "default",
            ],
            cwd=proj,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        base = proj / "build" / "builds" / build / build
        rep = base.with_suffix(".prelayout.json")
        assert rep.exists(), res.stdout[-3000:] + res.stderr[-3000:]
        out[build] = {
            "report": json.loads(rep.read_text()),
            "layout": json.loads(
                base.with_suffix(".layout-constraints.json").read_text()
            ),
        }
    return out


def _hits(report) -> set[tuple[str, str | None, str | None]]:
    return {(f["check"], f["part"], f["pin"]) for f in report["findings"]}


# (review finding, check id, part, pin)
REVIEW = [
    ("DB1627 footprint mirrored", "footprint.land", "t1", None),
    ("TCM2-33WX+ fed on pin 3", "pinmap.name_mismatch", "t1", "3"),
    ("TCM2-33WX+ primary dot is pin 6", "pinmap.name_mismatch", "t1", "6"),
    ("TCM2-33WX+ pin 5 left open", "pin.gnd_not_grounded", "t1", "5"),
    ("ADC-20-4+ pin 4 grounded", "rule.resistor_to", "cp101", "4"),
    ("ADC-20-4+ termination on ISOLATE", "pin.must_be_nc", "cp101", "5"),
    ("TPS7A94 FB_PG with no top resistor", "rule.divider", "u4", "5"),
    ("TPS7A5201RGRR does not exist", "bom.not_orderable", "u10", None),
    ("TPS7A52 needs >= 47 uF", "power.output_cap", "u10", None),
    ("ADC3669IRTDR not orderable", "bom.not_orderable", "u1", None),
    ("ADC3669 power-up order", "seq.order", "u1", None),
    ("SXLP-550+ cuts the band", "rf.band_coverage", "fl201", None),
    ("no zone-4 anti-alias filter", "rf.alias_rejection", None, None),
]


@pytest.mark.parametrize("what,check,part,pin", REVIEW, ids=[r[0] for r in REVIEW])
def test_before_reports_review_finding(built, what, check, part, pin):
    assert (check, part, pin) in _hits(built["before"]["report"])


@pytest.mark.parametrize(
    "what,check,part,pin", REVIEW[:-1], ids=[r[0] for r in REVIEW[:-1]]
)
def test_after_fix_is_clean(built, what, check, part, pin):
    assert (check, part, pin) not in _hits(built["after"]["report"])


def test_still_open_after_fix_pass(built):
    hits = _hits(built["after"]["report"])
    # Zone-4 rejection is still open in R3, and U7/U8 PG are still grounded.
    assert ("rf.alias_rejection", None, None) in hits
    assert ("seq.pg_grounded", "u7", None) in hits
    assert built["after"]["report"]["summary"]["error"] == 1


def test_layout_constraints(built):
    lc = built["after"]["layout"]
    assert {p["p"] for p in lc["diff_pairs"]} >= {"ADC_IN_P"}
    rails = {r["net"]: r for r in lc["rails"]}
    assert rails["BUCK_2V15"]["voltage"] == pytest.approx(2.13, abs=0.01)
    assert rails["AVDD_1V2"]["voltage"] == pytest.approx(1.2)
    assert "RF50" in lc["net_classes"]
