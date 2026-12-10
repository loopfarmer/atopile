"""Findings and the report the `prelayout` target writes."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


@dataclass
class Finding:
    check: str
    """Dotted id, e.g. `pin.must_be_nc`. Group = text before the first dot."""
    severity: Severity
    message: str
    part: str | None = None
    pin: str | None = None
    net: str | None = None
    cite: str | None = None
    """Where the rule comes from (datasheet section, house-rule citation)."""
    hint: str | None = None

    @property
    def group(self) -> str:
        return self.check.split(".", 1)[0]

    def key(self) -> str:
        return "|".join(str(x) for x in (self.check, self.part, self.pin, self.net))

    def render(self) -> str:
        where = ".".join(x for x in (self.part, self.pin) if x)
        if self.net:
            where = f"{where} [{self.net}]" if where else f"[{self.net}]"
        lead = f"{where}: " if where else ""
        s = f"{self.severity.value.upper():7} {self.check:28} {lead}{self.message}"
        if self.cite:
            s += f"\n{'':37}source: {self.cite}"
        if self.hint:
            s += f"\n{'':37}fix: {self.hint}"
        return s


@dataclass
class Report:
    design: str
    findings: list[Finding] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)
    checks_skipped: dict[str, str] = field(default_factory=dict)
    """check group -> why it did not run (missing input)."""
    waived: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    def add(self, f: Finding) -> None:
        self.findings.append(f)

    def extend(self, fs) -> None:
        self.findings.extend(fs)

    def sorted(self) -> list[Finding]:
        return sorted(
            self.findings,
            key=lambda f: (_ORDER[f.severity], f.check, f.part or "", f.pin or ""),
        )

    def count(self, severity: Severity) -> int:
        return sum(1 for f in self.findings if f.severity == severity)

    def to_dict(self) -> dict:
        return {
            "schema": "atopile.prelayout-report/1",
            "design": self.design,
            "summary": {s.value: self.count(s) for s in Severity},
            "checks_run": self.checks_run,
            "checks_skipped": self.checks_skipped,
            "stats": self.stats,
            "findings": [
                {**asdict(f), "severity": f.severity.value} for f in self.sorted()
            ],
            "waived": self.waived,
        }

    def write_json(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict(), indent=2))

    def render(self) -> str:
        lines = [f"Pre-layout checks: {self.design}"]
        lines.append(
            "  "
            + ", ".join(f"{self.count(s)} {s.value}" for s in Severity)
            + f"; {len(self.waived)} waived"
        )
        for group, why in sorted(self.checks_skipped.items()):
            lines.append(f"  not run: {group} ({why})")
        for f in self.sorted():
            lines.append(f.render())
        return "\n".join(lines)
