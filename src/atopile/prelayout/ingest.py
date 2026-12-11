"""Draft a part profile from a datasheet's pin table.

    python -m atopile.prelayout.ingest DATASHEET.pdf --mpn MPN [-o profile.yaml]
        [--package NAME] [--text DATASHEET.txt]

Reads the "Pin Functions" table (via `pdftotext -layout`, or a text file you
already extracted), guesses each pin's role from its name, type column and
description, collects orderable part numbers that share the MPN's stem, and
writes a profile with `status: draft`. Check every pin against the datasheet
before setting `status: verified`: tables that wrap, merge cells or list one
name for a range of pins are parsed heuristically.

Two common table layouts are handled:

    NO.  NAME      I/O  TYPE  DESCRIPTION        (number first)
    NAME   NO.     TYPE  DESCRIPTION              (name first; NO. may be "1, 5, 8")

When a table has one number column per package (e.g. "D, DGK" and "DBV"),
`--package` picks the column whose header contains that name.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_HEADING = re.compile(r"Pin Functions", re.I)
_END = re.compile(
    r"^\s*(\d+(\.\d+)*\s+)?(Specifications|Absolute Maximum|Thermal Information|"
    r"Pin Connection|Device and Documentation|ESD Ratings|Recommended Operating)",
    re.I,
)
_NUMS = re.compile(r"^(?:\d+|[A-Z]{1,2}\d{1,2})(?:\s*,\s*(?:\d+|[A-Z]{1,2}\d{1,2}))*$")
_RANGE = re.compile(r"^(\d+)\s*[-–]\s*(\d+)$")
_TYPE = {
    "I": "input",
    "O": "output",
    "I/O": "bidir",
    "IO": "bidir",
    "P": "power_in",
    "PWR": "power_in",
    "POWER": "power_in",
    "G": "gnd",
    "GND": "gnd",
    "A": "analog",
    "ANLG": "analog",
    "AI": "analog",
    "AO": "analog",
    "OD": "open_drain",
}
_DOC = re.compile(r"\b([A-Z]{4}\d{3}[A-Z]?)\b")


@dataclass
class PinRow:
    numbers: list[str]
    name: str
    type: str = ""
    desc: str = ""
    page: int = 0


@dataclass
class Draft:
    rows: list[PinRow] = field(default_factory=list)
    orderables: list[str] = field(default_factory=list)
    doc: str = ""


def pdf_text(pdf: Path) -> str:
    exe = shutil.which("pdftotext")
    if not exe:
        raise SystemExit("pdftotext (poppler) is needed: brew install poppler")
    return subprocess.run(
        [exe, "-layout", str(pdf), "-"], capture_output=True, text=True, check=True
    ).stdout


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]


def _numbers(cell: str) -> list[str] | None:
    cell = cell.strip()
    m = _RANGE.match(cell)
    if m and int(m.group(1)) < int(m.group(2)) <= int(m.group(1)) + 64:
        return [str(i) for i in range(int(m.group(1)), int(m.group(2)) + 1)]
    if _NUMS.match(cell):
        return [n.strip() for n in cell.split(",")]
    return None


def _is_name(cell: str) -> bool:
    return bool(
        re.match(r"^[A-Za-z+\-–±][\w+\-–±/*#()\[\]]{0,24}$", cell)
    ) and cell.upper() not in ("NO.", "NAME", "PIN", "TYPE", "I/O", "DESCRIPTION")


def _table_blocks(text: str, stem: str = "") -> list[tuple[int, list[str]]]:
    """(page, lines) for each pin-function table, continuation pages included.
    Tables headed for other parts ("Pin Functions: OPA2388 and OPA4388") are skipped."""
    blocks = []
    pages = text.split("\f")
    for pno, page in enumerate(pages, 1):
        lines = page.splitlines()
        for i, line in enumerate(lines):
            if _HEADING.search(line) and len(line.strip()) < 80:
                after = line.split(":", 1)[1] if ":" in line else ""
                if (
                    stem
                    and after.strip()
                    and not re.search(rf"\b{re.escape(stem)}\b", after, re.I)
                ):
                    continue
                body = []
                for ln in lines[i + 1 :]:
                    if _END.match(ln) or "Copyright ©" in ln:
                        break
                    body.append(ln)
                blocks.append((pno, body))
                break
    return blocks


def _package_column(lines: list[str], package: str | None) -> int | None:
    """Index (among number-like cells) of the column for `package`."""
    if not package:
        return None
    header = " ".join(lines[:8]).upper()
    if package.upper() not in header:
        return None
    # header order of package names = order of number columns
    names = re.findall(r"\b([A-Z]{1,4})\s*\(", header)
    return names.index(package.upper()) if package.upper() in names else None


def parse_pin_tables(
    text: str, package: str | None = None, stem: str = ""
) -> list[PinRow]:
    rows: list[PinRow] = []
    seen: set[str] = set()
    for page, lines in _table_blocks(text, stem):
        col = _package_column(lines, package)
        orphans: list[str] = []
        last: PinRow | None = None
        pending = ""  # first half of a name wrapped onto the line above its row
        for line in lines:
            cells = _cells(line)
            if not cells:
                continue
            row: PinRow | None = None
            if (
                len(cells) == 1
                and _is_name(cells[0])
                and cells[0].upper() not in _TYPE
                and len(cells[0]) < 16
            ):
                if last is not None and last.name.endswith(("_", "/")):
                    last.name += cells[0]  # second half of a wrapped name
                else:
                    pending = cells[0]
                continue
            if len(cells) == 1 and _numbers(cells[0]):
                # a number alone on its line: part of a merged cell (e.g. 7, 8 NC, 9)
                nums = _numbers(cells[0]) or []
                if last is not None and last.name.upper() in ("NC", "DNC", "NU"):
                    last.numbers += nums
                else:
                    orphans += nums
                continue
            first = _numbers(cells[0])
            if first and pending and len(cells) >= 2 and cells[1].upper() in _TYPE:
                row = PinRow(first, pending, page=page)
                rest = cells[1:]
            elif first and len(cells) >= 2 and _is_name(cells[1]):
                row = PinRow(first, cells[1], page=page)
                rest = cells[2:]
            elif _is_name(cells[0]) and len(cells) >= 2:
                numcols = []
                k = 1
                while k < len(cells) and (_numbers(cells[k]) or cells[k] in "—-"):
                    numcols.append(cells[k])
                    k += 1
                if not numcols:
                    continue
                pick = (
                    numcols[col]
                    if col is not None and col < len(numcols)
                    else (numcols[0])
                )
                nums = _numbers(pick)
                if not nums:
                    continue
                row = PinRow(nums, cells[0], page=page)
                rest = cells[k:]
            else:
                continue
            if rest and rest[0].upper() in _TYPE or (rest and rest[0] in "—-"):
                row.type = rest[0] if rest[0] not in "—-" else ""
                rest = rest[1:]
            if rest and rest[0].upper() in _TYPE:
                row.type = row.type or rest[0]
                rest = rest[1:]
            row.desc = " ".join(rest)
            pending = ""
            if orphans and row.name.upper() in ("NC", "DNC", "NU"):
                row.numbers = orphans + row.numbers
                orphans = []
            orphans = []
            if any(n in seen for n in row.numbers):
                continue  # second package table or a repeat
            seen.update(row.numbers)
            rows.append(row)
            last = row
    return rows


def guess_role(name: str, type_: str, desc: str) -> str:
    n = re.sub(r"[^A-Z0-9+\-]", "", name.upper().replace("–", "-"))
    d = desc.lower()
    if (
        n in ("NC", "DNC", "NU")
        or "do not connect" in d
        or "no internal connection" in d
    ):
        return "nc"
    if re.match(r"^(A|D|P)?GND\d*$|^VSS|^EP$|^PAD$", n) or type_.upper() in (
        "G",
        "GND",
    ):
        return "gnd"
    if re.match(r"^(EN|ENABLE|SHDN|ON)$", n):
        return "enable"
    if re.match(r"^(PG|PGOOD|POK|PWRGD)$", n):
        return "power_good"
    if re.match(r"^(FB|VFB|ADJ)$", n):
        return "feedback"
    if re.match(r"^(SW|LX|PH)\d*$", n):
        return "switch"
    if re.match(r"^(VOUT|OUT)\d*$", n) and re.search(r"regulat|power|output volt", d):
        return "power_out"
    if re.match(r"^(VIN|IN|PVIN)\d*$", n) and re.search(r"supply|power|input volt", d):
        return "power_in"
    if re.match(
        r"^(V(CC|DD|IN|BAT)|AVDD|DVDD|IOVDD|PVIN|V\+|V-)", n
    ) or type_.upper() in (
        "P",
        "PWR",
        "POWER",
    ):
        return "power_in"
    return _TYPE.get(type_.upper(), "")


def find_orderables(text: str, mpn: str) -> list[str]:
    # base number plus its first suffix letter and digits (TPS7A5301, LMK04832N)
    stem = re.match(r"^[A-Z]+\d+[A-Z]?\d*", mpn.upper())
    if not stem:
        return [mpn]
    found = set(re.findall(rf"\b({re.escape(stem.group(0))}[A-Z0-9\-]{{2,}})\b", text))
    keep = {
        f
        for f in found
        if "EVM" not in f
        and ("-" not in f or "-" in mpn)
        and abs(len(f) - len(mpn)) <= 3
    }
    keep.add(mpn)
    return sorted(keep)


def draft_profile(
    text: str,
    mpn: str,
    manufacturer: str = "",
    package: str | None = None,
    pads: int | None = None,
) -> dict:
    stem = re.match(r"^[A-Z]+\d+", mpn.upper())
    rows = parse_pin_tables(text, package, stem.group(0) if stem else "")
    if not rows:
        raise SystemExit("no pin-function table found")
    m = _DOC.search(text[:3000])
    pins = {}
    for r in rows:
        role = guess_role(r.name, r.type, r.desc)
        for k, num in enumerate(r.numbers):
            name = r.name if len(r.numbers) == 1 else f"{r.name}_{num}"
            spec = {"name": name}
            if role:
                spec["role"] = role
            short = re.sub(r"\s+", " ", r.desc)[:60].rstrip()
            spec["cite"] = f"pin functions p.{r.page}" + (f": {short}" if short else "")
            pins[str(num)] = spec
    nums = sorted(pins, key=lambda x: (0, int(x)) if x.isdigit() else (1, x))
    if pads:
        pad_list = [str(i) for i in range(1, pads + 1)]
    else:
        pad_list = nums
    return {
        "schema": "atopile.part-profile/1",
        "mpn": mpn,
        "manufacturer": manufacturer,
        "orderables": find_orderables(text, mpn),
        "datasheet": {"doc": m.group(1) if m else ""},
        "status": "draft",
        "package": {"pads": pad_list},
        "pins": {k: pins[k] for k in nums},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atopile.prelayout.ingest")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--mpn", required=True)
    ap.add_argument("--manufacturer", default="")
    ap.add_argument("--package", default=None, help="package column to use")
    ap.add_argument("--text", type=Path, default=None, help="pre-extracted text")
    ap.add_argument(
        "--pads", type=int, default=None, help="package pad count (incl. exposed pad)"
    )
    ap.add_argument("-o", "--out", type=Path, default=None)
    a = ap.parse_args(argv)
    text = a.text.read_text() if a.text else pdf_text(a.pdf)
    prof = draft_profile(text, a.mpn, a.manufacturer, a.package, a.pads)
    numeric = [int(k) for k in prof["pins"] if k.isdigit()]
    top = a.pads or (max(numeric) if numeric else 0)
    missing = [str(i) for i in range(1, top + 1) if str(i) not in prof["pins"]]
    if missing:
        print(f"not found in the pin table: {', '.join(missing)}", file=sys.stderr)
    head = (
        f"# Drafted by atopile.prelayout.ingest from {a.pdf.name}. Every pin, role\n"
        "# and orderable is a guess from the pin table: check it, then set\n"
        "# status: verified.\n"
    )
    out = head + yaml.safe_dump(prof, sort_keys=False, allow_unicode=True, width=100)
    if a.out:
        a.out.write_text(out)
        print(f"wrote {a.out} ({len(prof['pins'])} pins)")
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
