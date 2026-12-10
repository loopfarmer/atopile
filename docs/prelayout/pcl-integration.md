# Using pre-layout outputs in the pcl board builders

There are two routes, depending on whether the board is written in `.ato`.

## A. Boards with `.ato` sources (R2 digitizer, and future boards)

1. **Add the intent.** Copy `docs/prelayout/digitizer-overlay/prelayout.yaml` and `profiles/` next to the board's `ato.yaml`, for example `boards/uhf/uhf_fmc_digitizer/`. Edit the rails, classes and waivers to match. Profiles shared across boards can go in a common directory, listed under `profiles:` or in `ATO_PART_PROFILES`.
2. **Point it at the house rules.** Set `house: summit/advanced/class2`, and set `edaloop_src:` (or `ATO_EDALOOP_SRC`) to an edaloop checkout of `feat/house-rules`. Without edaloop, the fab checks are listed as not run and everything else still runs.
3. **Run it.**
   ```bash
   ~/atopile/scripts/ato-local build -b uhf_fmc_clocked -t prelayout -x default
   ```
   The target writes these files to `build/builds/<build>/`:
   - `<build>.prelayout.txt` and `.json`: the findings;
   - `<build>.layout-constraints.json`: the layout input.

   The build fails on any error unless `fail_on:` says otherwise.
4. **Fix the R2 sources first.** The first run reports a missing `SOT-23-6.kicad_mod` for the TPS3808. Until that file is added or renamed, `load-pcb` and later steps will crash.

## B. Python-built boards (R3: `build_*_r3.py`)

R3 is not written in `.ato`, so the builders feed the checks with their own netlist. Add an export at the end of a build:

```python
json.dump({"name": "uhf_fmc_dig_r3",
           "parts": {ref: {"mpn": p.mpn, "manufacturer": p.mfr,
                           "footprint": p.fp_file,   # relative to --footprints
                           "prefix": ref.rstrip("0123456789"), "value": p.value,
                           "pins": {num: {"names": [name]} for num, name in p.pins}}
                     for ref, p in parts.items()},
           "nets": {net: ["U7.3", "C12.1"] for net in nets}},   # "REF.PIN"
          open("build/uhf_fmc_dig_r3.net.json", "w"))
```

Then run the checks on it:

```bash
cd ~/atopile && .venv/bin/python -m atopile.prelayout ~/pcl/boards/uhf/uhf_fmc_digitizer/build/uhf_fmc_dig_r3.net.json --project ~/pcl/boards/uhf/uhf_fmc_digitizer --footprints ~/pcl/boards/uhf/uhf_fmc_digitizer/parts
```

This runs the same checks and writes the same outputs, with the same exit code. It exits 1 when there are errors. The netlist format is accepted by `atopile.prelayout.model.design_from_dict`.

## What the builders read from `layout-constraints.json`

The schema is `atopile.layout-constraints/1`.

| Key | Replaces in the builders |
|---|---|
| `layout_intent.vias.{through,micro}.{drill,pad}`, `min_track_mm`, `min_space_mm` | The hard-coded `VIA_*` and `MVIA_*` constants in `build_uhf_fmc_dig_r3.py`, `build_kria_carrier_r3.py` and `lib/r3_rf_models_and_ecad.py`. One source, already checked against the house. |
| `kicad.classes`, `kicad.netclass_patterns` | Drop-in for the `net_settings` block of the `.kicad_pro`. |
| `diff_pairs[] {p, n, class, width_mm, gap_mm, max_skew_mm, impedance_ohm}` | Arguments to `hdi.plan_coupled_pair` and the router's pair list. |
| `length_groups[] {nets, max_delta_mm}` | Length-tuning targets. Not enforced by atopile. |
| `rails[] {net, voltage, current_a, min_width_mm.{outer,inner}}` | Power-trace and pour widths. |
| `nets[] {name, pins}`, `parts[]` | Matching by member pins when net names differ (below). |
| `house` | The limits and cites used. edaloop still generates the KiCad DRU; this file does not replace it. |

**Name matching.** For `.ato` builds, net names come from `override_net_name`, or else from the atopile hierarchy. Nets with no hierarchical name get names like `N_conversion.adc_a.ac_jesd_ab_n.a`, which KiCad renames. The router must therefore match these nets by their `pins` list, not by name. Alternatively, add `override_net_name` to every net in a class or pair.

**Gate.** Before writing a PCB, a builder should refuse to continue when `.prelayout.json` has `summary.error > 0`, unless the run has a `--force`.

## Not changed

- Nothing was committed to `~/pcl`. The overlay and the export snippet above are proposals.
- The edaloop `feat/house-rules` branch is read through `edaloop.houserules.select()` and was not modified.
