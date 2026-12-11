# Pre-layout checks (`ato build -t prelayout`)

Design note. Branch `feature/prelayout-checks`.

## Why

Design reviews of a recent multi-board RF project found most of their problems after placement and routing, through KiCad ERC/DRC, a fab-capability audit and a datasheet pass. Examples:

- a balun fed on the wrong pin, on a mirror-image footprint;
- a coupler's termination on its "do not use" pin;
- a regulator feedback divider missing half its resistors;
- an invented MPN;
- a power-up order nobody enforced;
- an anti-alias filter whose passband stops inside the band;
- vias below what the fab can drill.

None of these needs a layout to detect. The netlist, the part numbers, the datasheet and the fab's limits are all known before placement. This feature moves those checks to the point where the design has just been compiled.

## What exists in atopile already

| atopile today | Stage |
|---|---|
| Shorted power interfaces, shorted power sources, incompatible interface types (`needs_erc_check`) | post-instantiation |
| `ElectricPower` without a voltage (`ERCFaultElectricPowerUndefinedVoltage`) | post-instantiation |
| `requires_external_usage`, `requires_pulls`, I2C address uniqueness, bus-parameter resolution | post-instantiation / post-solve |
| Lead-to-pad matching (`LeadPadMatchException`) | only when the footprint is loaded (`load-pcb`) |
| Part picking against JLC/LCSC, `part_lifecycle` | `picker` |
| Net naming, KiCad netlist, BOM | `prepare-nets`, `update-pcb` |

All of these rely on the typed standard library: `ElectricPower` with a voltage parameter, `I2C`, `DifferentialPair`, and so on. Many real designs use none of it. They are explicit `component`s with `signal X ~ pin N`, an MPN and a footprint file, connected by plain signals. On those designs atopile checks almost nothing. Even a missing footprint file only surfaces at `load-pcb`, as a Python traceback.

## Design

```
.ato ──compile──▶ graph ──extract──▶ Design (parts, pins, nets)          prelayout.yaml (intent)
                                         │                                     │
                    parts/profiles/*.yaml (datasheet as data) ──┐              │
                    edaloop house rules (select("<fab>/…")) ───┼──▶ checks ◀──┘
                                                                ▼
                     <build>.prelayout.{txt,json}   <build>.layout-constraints.json
```

- **Target.** The `prelayout` build target (`src/atopile/prelayout/build_step.py`) runs right after `post-instantiation-design-check` and before `load-pcb`. That means it still runs when a footprint is missing.
  - `ato build -b <build> -t prelayout` runs it alone, in under a second on a 200-part board.
  - Listing `prelayout` in a build's `targets:` runs it with every build.
- **Extraction** (`extract.py`). Each `is_atomic_part` becomes a `Part`. Its pins come from the `pin N` leads (their pad regex), and each pin's names come from the component's own `signal X ~ pin N` lines, which are direct edges only.
  - Nets are the connectivity of those leads.
  - A net is named by `override_net_name` if set; otherwise by the shallowest hierarchical signal on it; otherwise `N_<part>.<pin name>`.
- **Pure checks.** Every check is a function of the `Design` plus profiles plus constraints, with no graph access. That keeps them fast and testable.
  - `python -m atopile.prelayout netlist.json --project DIR` runs the same checks on a netlist that did not come from atopile, for example a Python board builder's `conn()` table.
- **Part profiles** (`profiles.py`, schema `atopile.part-profile/1`) hold the datasheet as data, one YAML file per MPN or MPN glob. They contain:
  - orderables and lifecycle;
  - package pads and, optionally, the land geometry;
  - every pin's datasheet name and role (`gnd`, `nc`, `power_in`, `enable`, `power_good`, `feedback`, `rf_in`, …);
  - cross-pin rules (`divider`, `resistor_to`, `same_net`, `not_net`, `series_cap`, `pull_up`);
  - `regulator`, `supplies`, `sequence`, `supervisor`, `diff_pairs` and `rf` blocks.

  Each rule and block carries a `cite`, and a profile carries `status: verified | draft`. Every finding repeats the citation and the status.
- **Design intent** (`constraints.py`, `prelayout.yaml` next to `ato.yaml`) holds what the netlist cannot express:
  - rail voltages and external budgets;
  - extra loads;
  - net classes (impedance, width, gap, skew), diff pairs and length groups;
  - board stackup facts;
  - the house selection;
  - `layout_intent`, the via and track geometry the layout tool will use;
  - the RF band, sample rate and chains;
  - waivers and `fail_on`.

  A `builds:` map overrides any key per build.
- **Fab-house rules** (`houserules.py`) call edaloop's `select()` (branch `feat/house-rules`, unmodified), either installed or through `edaloop_src`. atopile holds no house numbers. If edaloop is missing, the report lists the fab check under "not run" with the reason.
- **Outputs:**
  - `<build>.prelayout.txt` and `.json`: findings sorted by severity, each with its check id, part, pin, net, message, source and fix; plus the checks that did not run and why, stats such as the enable topology, and the waivers;
  - `<build>.layout-constraints.json`: see below.
- **Gating.** With `fail_on: error` (the default), any error fails the build target. `fail_on: warning` and `fail_on: never` are also available.

## Check list

✓ = implemented and tested; ◐ = partial; ✗ = gap.

### Electrical rules
| Check | id | Status |
|---|---|---|
| Pin that must be NC is connected (profile `nc`, or names NC/DNC/NU) | `pin.must_be_nc` | ✓ |
| Ground pin not on a ground net | `pin.gnd_not_grounded` | ✓ |
| Enable, feedback, RF or supply pin tied to ground | `pin.role_grounded` | ✓ |
| Unconnected pin; error for required roles (power, enable, feedback, RF, input), warning otherwise; skipped where the profile marks the pin `float_ok` (e.g. EN with an internal pull-up) | `pin.floating` | ✓ |
| Cross-pin datasheet rules: divider, resistor to X with an ohm window, same net, not net, series cap, pull-up | `rule.*` | ✓ |
| Driver contention: two parts with push-pull `output` / `power_out` / `switch` pins on one net (pins marked `tristate: true` don't count); a push-pull output on ground; open-drain sharing a net with push-pull | `net.contention`, `net.output_grounded`, `net.open_drain_vs_push_pull` | ✓ |
| Logic levels: driver high and low against receiver VIH/VIL, and the most a driver (or an open-drain pull-up rail) can put on a net against the receiver's absolute maximum. Levels come from a profile `logic:` block (volts, fractions of a supply pin's rail, or `voh_drop_v`); nets that leave the board take a `logic_domains` entry in `prelayout.yaml` (by net name, or by connector `parts` and `pin_names`) | `logic.overvoltage`, `logic.high_too_low`, `logic.low_too_high` | ✓ where profiles have `logic` |
| Undriven inputs; open-drain with no pull-up | — | ✗ |

### Footprint and datasheet consistency
| Check | id | Status |
|---|---|---|
| Footprint file exists, before `load-pcb` | `footprint.missing` | ✓ |
| Declared pin with no pad; pads no pin declares | `footprint.pin_without_pad`, `footprint.pad_without_pin` | ✓ |
| Pad set against the datasheet package | `footprint.pads_vs_package` | ✓ |
| Land geometry against the datasheet land: rotation allowed, **mirror image detected**, pad size | `footprint.land` | ✓ where the profile has `land` |
| Component pin names against datasheet pin names | `pinmap.name_mismatch`, `pinmap.unknown_pin` | ✓ |
| Symbol (`.kicad_sym`) pins against the component: a connected pin the symbol lacks (never reaches the schematic), name mismatch, `no_connect` pin on a net, symbol pins the component doesn't declare | `symbol.pin_missing`, `symbol.name_mismatch`, `symbol.nc_connected`, `symbol.pin_extra` | ✓ |

### Power
| Check | id | Status |
|---|---|---|
| Rail voltage: `prelayout.yaml`, else the regulator (FB divider × vref, Iset × R, fixed), else the net name | stats/export | ✓ |
| Divider voltage against the net name | `power.vout_vs_name` | ✓ |
| Supply pin range and absolute maximum; regulator VIN range | `power.voltage_range` | ✓ where the profile gives ranges |
| Step-down regulator set above its input; LDO dropout | `power.vout_above_vin`, `power.dropout` | ✓ |
| Minimum output capacitance (values from the value field or the component name) | `power.output_cap` | ✓ |
| Decoupling present per supply rail, and count per pin | `power.no_decoupling`, `power.decoupling_count` | ✓ (count only, not placement) |
| Rail current through LDOs and bucks (efficiency), against regulator rating and external budget | `power.regulator_current`, `power.budget`, `power.regulator_margin` | ✓ |
| IPC-2221 copper width per rail (exported), against declared net-class width | `power.trace_width` | ✓ |
| LDO dissipation and thermal | — | ✗ (Vin−Vout)·I is one line; θJA belongs in profiles |

### Sequencing
| Check | id | Status |
|---|---|---|
| Enable topology per regulator (tied to rail, PG of X, supervisor on rail Y, floating) | stats `enable_topology` | ✓ |
| PG tied to ground | `seq.pg_grounded` | ✓ |
| Datasheet power-up order against the PG/supervisor gating, transitively | `seq.order` | ✓ |
| Ramp rates and soft-start timing | — | ✗ needs RC values and datasheet ramp limits |

### Signals and layout constraints
| Check | id | Status |
|---|---|---|
| Net classes from patterns; conflicts; empty classes | `netclass.*` | ✓ |
| Diff pairs from datasheet pin pairs, net names (`_P/_N`, `P/M`, `+/-`) and `prelayout.yaml` | export | ✓ |
| Orphan leg, polarity inverted against names, legs in different classes, pair with no diff class, legs reaching different parts (AC-coupling aware) | `diff.*` | ✓ |
| Length groups, skew, impedance, width, gap exported for the router; KiCad `net_settings` fragment | export | ✓ |
| Impedance classes declared on a stackup the fab hasn't confirmed | `fab.impedance_unconfirmed` | ✓ |
| Width and gap computed from the stackup | — | ✗ out of scope (fab or field solver) |

### BOM and lifecycle
| Check | id | Status |
|---|---|---|
| Missing or placeholder manufacturer/MPN | `bom.mpn_missing` | ✓ |
| MPN not among the datasheet orderables (incl. an unknown suffix on a known family) | `bom.not_orderable` | ✓ |
| Lifecycle NRND/EOL/obsolete (recorded in the profile) | `bom.lifecycle` | ◐ offline; live distributor data is not wired in |
| Non-passive part with no profile, i.e. unchecked against its datasheet | `bom.no_profile` | ✓ |

### Fab house (edaloop)
| Check | id | Status |
|---|---|---|
| Through/micro via drill and ring | `fab.through_drill`, `fab.through_ring`, `fab.micro_*` | ✓ |
| Through-via aspect ratio | `fab.aspect_ratio` | ✓ |
| Track and space floors, net-class width and gap | `fab.track_width`, `fab.spacing` | ✓ |
| Unfilled signal via-in-pad; fill below the house's minimum fill drill | `fab.via_in_pad`, `fab.via_fill_drill` | ✓ |
| House package not signed off | `fab.house_draft` | ✓ (info) |
| Copper to edge, hole to hole, layer count | — | ◐ exported; checked by edaloop on the board |

### RF
| Check | id | Status |
|---|---|---|
| Filter passband or part rated range covers the band | `rf.band_coverage` | ✓ |
| Alias image bands from the sample rate, or given; guaranteed (not typical) rejection per chain | `rf.alias_rejection` | ✓ |
| Friis cascade (gain, NF) when every stage has data | `rf.cascade` | ◐ engine done; profiles don't carry gain/NF yet |
| S-parameter cascade, mismatch | — | ✗ stays in the project's RF models |

## Layout constraints output

`<build>.layout-constraints.json` (schema `atopile.layout-constraints/1`) is the input a layout tool or board script reads:

| Key | Contents |
|---|---|
| `layout_intent` | Via geometry (`vias.{through,micro}.{drill,pad}`), `min_track_mm`, `min_space_mm`, `via_in_pad`, already checked against the house. |
| `net_classes` | Impedance, width, gap, skew and member nets per class. |
| `kicad.classes`, `kicad.netclass_patterns` | Drop-in `net_settings` block for a `.kicad_pro`. |
| `diff_pairs[]` | `p`, `n`, `class`, `width_mm`, `gap_mm`, `max_skew_mm`, `impedance_ohm`. |
| `length_groups[]` | `nets`, `max_delta_mm` (exported, not enforced). |
| `rails[]` | `net`, `voltage`, `current_a`, `min_width_mm.{outer,inner}` (IPC-2221). |
| `nets[]`, `parts[]` | Member pins per net, for matching when net names differ. |
| `house` | The limits and citations used. |

Nets with no hierarchical name get names like `N_<part>.<pin>`, which KiCad renames, so match those by their `pins`. `override_net_name` avoids the problem for nets in a class or pair.

For netlists that don't come from atopile (for example a Python board script), write the JSON accepted by `atopile.prelayout.model.design_from_dict` and run:

```bash
python -m atopile.prelayout netlist.json --project DIR [--build NAME] [--footprints DIR]
```

It writes the same outputs and exits 1 when there are errors. A starting `prelayout.yaml` is in `test/prelayout/fixtures/rf_adc_example/`.

## Example fixture

`test/prelayout/fixtures/rf_adc_example` holds an RF front end (coupler, filter, balun), an ADC and its supplies, built twice: `before.ato` with seeded faults and `after.ato` with them fixed. `test_prelayout_build.py` asserts each fault is found in `before` and gone in `after`.

| Seeded fault | Caught by |
|---|---|
| Via drill and ring, track spacing and via-in-pad below the house limits | `fab.through_drill`, `fab.through_ring`, `fab.micro_ring`, `fab.spacing`, `fab.via_in_pad` |
| Impedance classes on an unconfirmed stackup | `fab.impedance_unconfirmed` (warning) |
| Filter whose passband stops inside the band | `rf.band_coverage` |
| Balun symbol with a wrong pin map, on a mirrored land | `pinmap.name_mismatch`, `pin.gnd_not_grounded`, `footprint.land` |
| No enforced power-up order | `seq.order`, `seq.pg_grounded` |
| MPN that isn't an orderable part | `bom.not_orderable` |
| LDO output capacitance below the datasheet minimum | `power.output_cap` |
| Power-good divider missing its top resistor | `rule.divider` |
| Coupler termination on the wrong pin | `rule.resistor_to`, `pin.must_be_nc` |
| No anti-alias rejection in Nyquist zone 4 (left open in `after` too) | `rf.alias_rejection` |

## Gaps and next steps

1. **Profiles are written by hand.** That is the price of catching wrong-pin bugs, because the data has to come from the datasheet. Steps to make it cheaper:
   - `python -m atopile.prelayout.ingest DATASHEET.pdf --mpn MPN [--package DBV] [--pads N] -o profile.yaml` drafts a profile from the PDF's "Pin Functions" table (needs `pdftotext`): pins, guessed roles, orderables, `status: draft`. It lists pins it could not find; check every pin before setting `status: verified`;
   - a profile library shared across projects.
2. **Typed-stdlib bridge.** Designs that do use `ElectricPower` and similar could feed rail voltages straight from the solver.
   - Profiles could become a trait (`has_part_profile`), so the checks sit in `implements_design_check`.
   - The extractor already works on any `is_atomic_part`.
3. **Undriven inputs and supply ramp:** see the ✗ rows above.
4. **Net names for unnamed nets** follow the atopile hierarchy, not KiCad's final names. The layout constraints therefore carry member pins for matching. Use `override_net_name` on anything the router must recognise.
