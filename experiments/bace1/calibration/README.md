# BACE1 paired judge calibration

This panel was selected before inspecting any calibration predictions. Its baseline
is Git commit `8c796c4b223aed81b454a1c8514f354dd3181dcc` and its historical
pilot is `20261128-v0001-mig90-r01`. Keep the selected pilot structures and all
prediction and audit files in private storage.

## Panel and comparison

Use the fully specified AZD3293 (CHEMBL3989948), the 4DJX crystal ligand 0KQ,
four compounds measured in the same human BACE1 biochemical TR-FRET assay,
and pilot rows 42, 80, 97, 28, 78, 96 and 85. AZD3293 has an independently
measured IC50 of 0.60 nM. The four common-assay IC50 values are 19.8, 163, 803
and 5,870 nM. 0KQ is a pose control. Its biochemical Ki and cellular Aβ40 IC50
are different endpoints and are excluded from the biochemical IC50 comparison.

Use one B200 MIG 4g.90gb allocation with a 29-minute hard limit. Use the
published panel order, a separate Boltz invocation seeded with 42 for each new
arm, and rank 0. Keep the original single structure sample and five affinity
samples in both arms. The sole prediction option varied is `--use_potentials`.
Reuse original pilot defaults only when the roster, configuration, environment,
input, output hashes and receipts agree. No crystal pose or potency label is
supplied to the model. Do not select a different pose by looking at its score.
The optional five-structure-sample arm is deferred to preserve the time budget.

## Readout

For each complete pair, compare specified tetrahedral and double-bond stereo,
minimum interfacial van der Waals distance ratio (pass at ≥0.75), and distance
to the catalytic Asp dyad (pass at ≤4.5 Å). List both rescued and newly
introduced failures. Report paired counts and exact two-sided McNemar results.
This purposive diagnostic panel has limited power, particularly for new dyad
failures. No noninferiority margin or population-level claim is prespecified.

Report the raw score proxy `6 - affinity_pred_value` and whether it reaches 7
for each measured biochemical IC50 below 100 nM, including cases with geometry
warnings. Separately report the full existing hit rule with geometry and
binding probability ≥0.5. Compare the four common-assay compounds' score
ordering where available. Keep technical failures and time-limited arms visible.

## Reproduction

Generate a private panel from the digest-checked original pilot roster with
`python prepare_panel.py PILOT_CSV PRIVATE_PANEL_CSV`. On Betty, check the
staged sources and panel with `python3 -B run.py --judge JUDGE --panel PANEL --output NEW --preflight`.
From the staged private calibration directory submit
`sbatch --account=ACCOUNT run.sbatch JUDGE PANEL NEW` with absolute paths.
After the job ends, finish interrupted QC on saved predictions with
`python3 -B run.py --judge JUDGE --panel PANEL --output NEW --qc-only`.
Then run `python3 -B report.py --panel PANEL --run-root NEW --run-ended`.

## Ten remaining pairs on a full B200

The independent Colab T4 run completed AZD3293 and pilot rows 42 and 80.
The full-B200 follow-up uses the other ten rows in their original order. Its
private panel SHA-256 is
`4b7e171641368da055109f28bfcdb7936fe57af422c5742856a71035b19b257b`.
The full GPU produces both arms of every pair, including the five pilots with
an archived MIG90 default. This requires twenty new predictions and preserves
the same seed, weights, rank and molecular gates. Report the full-B200 and T4
strata separately. These calibration cases do not enter the pilot hit rate.

The full-B200 allocation has a 29-minute limit. Its runner checks the short
node-local socket path before inference. Run the CPU preflight with
`python3 -B run.py --full-b200 --judge JUDGE --panel PANEL --output NEW --preflight`.
Submit `full_b200.sbatch JUDGE PANEL NEW` in the private staged directory.
For CPU closeout, submit `finish.sbatch GPU_JOB JUDGE PANEL NEW` with an
`afterany:GPU_JOB` dependency. Keep the original pilot's evidence and its
0/100 decision with its registered judge.

## Sources

- [AZD3293 human BACE1 measurement, Table 1](https://doi.org/10.3233/JAD-150834)
- [0KQ structure](https://www.rcsb.org/ligand/0KQ) and [original activity study](https://doi.org/10.1016/j.bmcl.2012.02.013)
- [Common-assay primary measurements, US8865911B2 Table 2](https://patents.google.com/patent/US8865911B2/en) and [ChEMBL assay CHEMBL3705805](https://www.ebi.ac.uk/chembl/api/data/assay/CHEMBL3705805.json)
