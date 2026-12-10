# Demo: pre-layout checks on the UHF FMC digitizer

Run 2026-12-09 on branch `feature/prelayout-checks`.

## 1. The real digitizer `.ato` (R2 sources)

The source is pcl `boards/uhf/uhf_fmc_digitizer`, build `uhf_fmc_clocked`: 199 parts, 179 nets. The overlay files in `digitizer-overlay/` were copied next to its `ato.yaml`:

- `prelayout.yaml`: rails, loads, net classes, house selection and R3 layout intent;
- four part profiles, for the ADS54J66, TPS62933F, TPS7A53 and TPS3808G01.

Nothing was changed in `~/pcl`; the copy lives in scratch.

```bash
~/atopile/scripts/ato-local build -b uhf_fmc_clocked -t prelayout -x default
```

The run takes about 0.5 s and reports **9 errors, 47 warnings, 6 waived**.

| Finding | What it means | Found in the review? |
|---|---|---|
| `footprint.missing` | The TPS3808 supervisor names `SOT-23-6.kicad_mod`, which is not in `parts/`. Today this surfaces only as a `load-pcb` traceback. | no (the build crashed first) |
| `pin.floating` ×4 | EN is unconnected on the avdd_high, avdd_low, iovdd and timing TPS62933 bucks. The datasheet says EN must not float. | no |
| `power.voltage_range` ×3 | The dvdd, iovdd and timing bucks are fed from the 3.3 V FMC rail. The TPS62933 needs a VIN of at least 3.8 V. | no |
| `power.vout_above_vin` | The timing buck's divider sets 3.94 V from a 3.3 V input, which a step-down converter cannot produce. | no |

The warnings fall into three groups:

- **Unconnected ADS54J66 inputs and pins:** channels A–D and PDN. These are real decisions to record as waivers or to tie off.
- **Unused LMK outputs, and LDO power-good pins left floating.**
- **`bom.no_profile` ×4:** the FMC connector, LMK, OPA388 and VCXO have no profile.

The power budget resolved every rail voltage from the feedback dividers. Both the 12 V and the 3P3V FMC rails come in under their budget. The report also lists the per-rail IPC-2221 copper widths, and 20 diff pairs exported with their classes.

The full report and the `layout-constraints.json` are in the session notes folder, not in this repo, because they contain fab-house limits.

All of these are R2-design errors that the R2 board carried into layout. The R3 boards are hand-written Python builders, so this run cannot cover them directly. Section 2 covers R3 through a fixture instead.

## 2. The R3 review, rebuilt as `.ato`

`test/prelayout/fixtures/review_r3` encodes the R3 sections that the 2026-12-09 critical review commented on:

- the hub's coupler and filter chain;
- the digitizer's balun front end;
- the R3 LDO, buck and sequencing block;
- the via and track intent.

It has two builds:

- `before`: the design as reviewed;
- `after`: the design with the review's fixes applied.

The datasheet profiles come from the PDFs in `boards/uhf/datasheets`, for the TCM2-33WX+, ADC-20-4+, SXLP-550+ and LFCN-630+, and from the review's own datasheet notes.

**`before`** has 25 errors. With a made-up house rule set in the tests, or the real one in the demo, the breakdown is:

| Errors | Review item |
|---|---|
| `fab.through_drill`, `fab.through_ring`, `fab.micro_ring`, `fab.spacing`, `fab.via_in_pad` | §1–3 HDI capability |
| `rf.band_coverage` (SXLP-550+) | §5 filter in band |
| `pinmap.name_mismatch` ×5, `pin.gnd_not_grounded`, `footprint.land` (mirror image) | §6 TCM2-33WX+ |
| `seq.order` ×3 | §7 sequencing |
| `bom.not_orderable` ×2 (TPS7A5201RGRR, ADC3669IRTDR) | fix pass |
| `power.output_cap` (TPS7A52, below 47 µF) | fix pass |
| `rule.divider` ×3 (TPS7A94 FB_PG) | fix pass |
| `rule.resistor_to`, `pin.must_be_nc` (ADC-20-4+) | datasheet pass |
| `rf.alias_rejection` (zone 4) | still open |

**`after`** has 1 error: zone-4 alias rejection. It is correct that this remains, because the R3 hub still lacks it.

`after` also keeps these warnings:

- `seq.pg_grounded` on the two bucks whose PG R3 still ties to ground;
- `fab.impedance_unconfirmed`;
- two decoupling counts.

`test_prelayout_build.py` asserts each review item above. A regression in either the checks or the fixture fails the test.

## What stays out of reach

The checks cannot catch anything that is not a property of the netlist, the BOM or the declared intent:

- stale fab drawings;
- the fidelity of LTCC/Cauer simulation models;
- a coupler part chosen whose datasheet nobody profiled (PHA-1+ vs PHA-1H+ shows up only as `bom.no_profile`).
