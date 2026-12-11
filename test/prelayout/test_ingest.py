"""Draft profiles from synthetic pin tables (no vendor text in the repo)."""

from __future__ import annotations

from atopile.prelayout.ingest import draft_profile, find_orderables, guess_role

NUMBER_FIRST = """\
XYZ1234 datasheet ABCD123C
                                  Pin Functions
        PIN
NO.          NAME          I/O    TYPE      DESCRIPTION
1            OUTA           O     Prog      Output A.
2            OUTA*          O     Prog      Output A complement.
             SYNC/REQ_
3                           I     CMOS      Sync input.
             IN
4
5            NC             —     —         Do not connect.
6
7            VCC1                 PWR       Power supply for the core.
8            GND                  GND       Ground.
Recommended Operating Conditions
\f
Ordering: XYZ1234NKDT XYZ1234NKDR XYZ1234EVM XYZ1234-Q1
"""

NAME_FIRST = """\
                    Pin Functions: XYZ77
          NAME      D (SOIC)     DBV (SOT-23)    I/O    DESCRIPTION
          -IN          2              4           I     Inverting input
          +IN          3              3           I     Noninverting input
          NC         1, 5, 8          —           —     No internal connection
          OUT          6              1           O     Output
          V+           7              5           —     Positive power supply
\f
                    Pin Functions: XYZ277 and XYZ477
          OUTA         1                          O     Output A
"""


def test_number_first_table():
    prof = draft_profile(NUMBER_FIRST, "XYZ1234NKDT", pads=8)
    pins = prof["pins"]
    assert pins["1"]["name"] == "OUTA"
    assert pins["3"]["name"] == "SYNC/REQ_IN"  # name wrapped over two lines
    assert {pins[n]["role"] for n in ("4", "5", "6")} == {"nc"}  # merged NC cell
    assert pins["7"]["role"] == "power_in"
    assert pins["8"]["role"] == "gnd"
    assert prof["status"] == "draft"
    assert prof["datasheet"]["doc"] == "ABCD123C"
    assert prof["orderables"] == ["XYZ1234NKDR", "XYZ1234NKDT"]


def test_name_first_table_with_package_columns():
    prof = draft_profile(NAME_FIRST, "XYZ77IDBVR", package="DBV")
    pins = prof["pins"]
    assert pins["1"]["name"] == "OUT"
    assert pins["4"]["name"] == "-IN"
    assert pins["5"]["role"] == "power_in"
    assert "8" not in pins  # NC row has no DBV pin; the dual-part table is skipped


def test_roles_and_orderables():
    assert guess_role("IN", "I", "Input supply voltage") == "power_in"
    assert guess_role("OUT", "O", "Regulated output voltage") == "power_out"
    assert guess_role("EN", "I", "") == "enable"
    assert guess_role("SW", "P", "") == "switch"
    assert find_orderables("ABC1201RPSR ABC1201RPST ABC1401RPS", "ABC1201RPSR") == [
        "ABC1201RPSR",
        "ABC1201RPST",
    ]
