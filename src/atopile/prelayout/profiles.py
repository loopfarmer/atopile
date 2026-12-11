"""Part profiles: what a datasheet says about one part, as data.

A profile is a YAML file (schema `atopile.part-profile/1`) keyed by MPN. It is
written once per part from the datasheet, every rule with a citation, and then
every design that uses the part is checked against it. See
`docs/prelayout-checks.md` for the full format; in short:

    schema: atopile.part-profile/1
    mpn: TCM2-33WX+                 # or a list; `*` globs allowed
    orderables: [TCM2-33WX+]        # the MPN in the design must be one of these
    lifecycle: active
    datasheet: {doc: "Mini-Circuits TCM2-33WX+ Rev ...", url: ...}
    status: verified | draft
    package:
      case: DB1627
      pads: ["1", "2", "3", "4", "5", "6"]
      land: {pad_size: [0.76, 1.65], pads: {"1": [-1.27, -1.59], ...}, cite: PL-364}
    pins:
      "6": {name: PRIMARY_DOT, role: rf_in, cite: "pin connections"}
      "5": {name: GND, role: gnd}
      "1": {name: NOT_USED, role: nc}
    rules:                          # cross-pin rules
      - {pin: FB_PG, divider: {top: OUT, bottom: GND}, cite: "SBVS336C 8.1.5"}
    regulator: {...}  supplies: [...]  sequence: [...]  rf: {...}

Roles drive the generic pin checks: `gnd` must be on a ground net, `nc` must be
unconnected, `power_in` must be on a rail (and is checked for voltage and
decoupling), `required` must be connected, `rf_in`/`rf_out` are RF ports.
"""

from __future__ import annotations

import fnmatch
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

SCHEMA = "atopile.part-profile/1"

ROLES = {
    "gnd",
    "nc",
    "power_in",
    "power_out",
    "required",
    "input",
    "output",
    "open_drain",
    "bidir",
    "analog",
    "rf_in",
    "rf_out",
    "rf",
    "passive",
    "enable",
    "power_good",
    "feedback",
    "switch",
}


class ProfileError(ValueError):
    pass


@dataclass
class PinSpec:
    number: str
    name: str = ""
    role: str = ""
    cite: str | None = None
    voltage: dict[str, float] | None = None
    # Datasheet allows leaving the pin open (e.g. EN with an internal pull-up).
    float_ok: bool = False
    # Logic levels for this pin, over the profile's top-level `logic:`.
    logic: dict[str, Any] | None = None
    # Output can be put in high impedance (bus, tri-state): not a fixed driver.
    tristate: bool = False


@dataclass
class Profile:
    path: Path
    mpn_patterns: list[str]
    raw: dict[str, Any]
    pins: dict[str, PinSpec] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.mpn_patterns[0]

    @property
    def datasheet(self) -> str:
        ds = self.raw.get("datasheet") or {}
        if isinstance(ds, str):
            return ds
        return ds.get("doc") or ds.get("url") or ""

    def cite(self, local: str | None = None) -> str:
        base = self.datasheet or self.path.name
        status = self.raw.get("status", "draft")
        s = f"{base}, {local}" if local else base
        return s if status == "verified" else f"{s} (profile status: {status})"

    def pin_by_name(self, name: str) -> PinSpec | None:
        key = name.upper()
        for p in self.pins.values():
            if p.name.upper() == key:
                return p
        return None

    def pins_named(self, name: str) -> list[PinSpec]:
        """Pins whose name is `name`, or `name_<n>` / `name<n>` (multi-pin rails)."""
        key = name.upper()
        out = []
        for p in self.pins.values():
            n = p.name.upper()
            if (
                n == key
                or n.startswith(key + "_")
                or (n.startswith(key) and n[len(key) :].isdigit())
            ):
                out.append(p)
        return out

    def resolve_pins(self, ref: str | list[str]) -> list[str]:
        """Pin numbers for a name, a number, or a list of either."""
        refs = ref if isinstance(ref, list) else [ref]
        out: list[str] = []
        for r in refs:
            r = str(r)
            if r in self.pins:
                out.append(r)
                continue
            found = self.pins_named(r)
            if not found:
                raise ProfileError(f"{self.path.name}: no pin named {r!r}")
            out.extend(p.number for p in found)
        return out

    def matches(self, mpn: str) -> bool:
        return any(
            fnmatch.fnmatchcase(mpn.upper(), p.upper()) for p in self.mpn_patterns
        )


def _load_one(path: Path) -> list[Profile]:
    docs = list(yaml.safe_load_all(path.read_text()))
    out = []
    for doc in docs:
        if not doc:
            continue
        if doc.get("schema") != SCHEMA:
            raise ProfileError(f"{path}: schema must be {SCHEMA!r}")
        mpn = doc.get("mpn")
        if not mpn:
            raise ProfileError(f"{path}: no mpn")
        patterns = [mpn] if isinstance(mpn, str) else list(mpn)
        prof = Profile(path=path, mpn_patterns=patterns, raw=doc)
        for num, spec in (doc.get("pins") or {}).items():
            spec = spec or {}
            if isinstance(spec, str):
                spec = {"name": spec}
            role = spec.get("role", "")
            if role and role not in ROLES:
                raise ProfileError(f"{path}: pin {num}: unknown role {role!r}")
            prof.pins[str(num)] = PinSpec(
                number=str(num),
                name=str(spec.get("name", "")),
                role=role,
                cite=spec.get("cite"),
                voltage=spec.get("voltage"),
                float_ok=bool(spec.get("float_ok", False)),
                logic=spec.get("logic"),
                tristate=bool(spec.get("tristate", False)),
            )
        out.append(prof)
    return out


class ProfileLibrary:
    def __init__(self, profiles: list[Profile] | None = None):
        self.profiles = profiles or []
        self.errors: list[str] = []

    @classmethod
    def load(cls, dirs: list[Path]) -> "ProfileLibrary":
        lib = cls()
        for d in dirs:
            if not d.exists():
                continue
            files = [d] if d.is_file() else sorted(d.rglob("*.yaml"))
            for f in files:
                try:
                    lib.profiles.extend(_load_one(f))
                except (ProfileError, yaml.YAMLError) as e:
                    lib.errors.append(str(e))
        return lib

    @classmethod
    def from_dicts(cls, docs: list[dict]) -> "ProfileLibrary":
        """For tests: profiles given inline."""
        import tempfile

        lib = cls()
        tmp = Path(tempfile.mkdtemp(prefix="ato-profiles-"))
        for i, d in enumerate(docs):
            p = tmp / f"p{i}.yaml"
            p.write_text(yaml.safe_dump({"schema": SCHEMA, **d}))
            lib.profiles.extend(_load_one(p))
        return lib

    def find(self, mpn: str) -> Profile | None:
        exact = [
            p
            for p in self.profiles
            if mpn.upper() in (m.upper() for m in p.mpn_patterns)
        ]
        if exact:
            return exact[0]
        for p in self.profiles:
            if p.matches(mpn):
                return p
        return None

    def find_family(self, mpn: str) -> Profile | None:
        """A profile whose orderables or patterns share the MPN's base part.

        Used to say "TPS7A5201RGRR is not an orderable of TPS7A52" instead of
        "no profile".
        """
        up = mpn.upper()
        best, best_len = None, 0
        for p in self.profiles:
            names = list(p.mpn_patterns) + list(p.raw.get("orderables") or [])
            for n in names:
                stem = n.upper().rstrip("*")
                k = 0
                while k < min(len(stem), len(up)) and stem[k] == up[k]:
                    k += 1
                if k >= 6 and k > best_len:
                    best, best_len = p, k
        return best
