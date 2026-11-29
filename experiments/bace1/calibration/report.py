"""Compare paired default and --use_potentials BACE1 calibration predictions.

Run with --panel panel.csv --run-root RUN [--output-dir DIR]. The default
output directory is RUN/report. Both outputs are private calibration reports.
"""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import tempfile


MODES = ("default", "potentials")
PB = {"sanitization": "Sanitization", "bond_lengths": "Bond lengths",
      "internal_clash": "Internal steric clash", "bond_angles_advisory": "Bond angles"}
GATES = ("stereo", "vdw", "dyad", "sanitization", "bond_lengths", "internal_clash")
ENDPOINTS = (*GATES, "geometry", "proxy_ge_7", "probability_ge_half", "gated_hit")
NUMERIC = ("predicted_pic50", "probability", "min_vdw_ratio", "dyad_angstrom")
MODE_FIELDS = ("state", "detail", "source", "blind_id", "input_sha256", "status", *NUMERIC,
               *ENDPOINTS, "bond_angles_advisory", "failed_gates",
               "specified_stereo_count", "stereo_mismatches")
ARTIFACTS = ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json")
VALUE = "affinity_pred_value"
PROB = "affinity_probability_binary"


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain an object")
    return data


def finite(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"expected a finite number, got {value!r}")
    return value


def boolean(value):
    if type(value) is not bool:
        raise ValueError(f"expected a boolean, got {value!r}")
    return value


def inspect_mode(folder, row, expected_options, ended, recompute_job):
    receipt_file = folder / "receipt.json"
    failure_file = folder / "failure.json"
    if failure_file.exists():
        if receipt_file.exists():
            raise ValueError("both failure.json and receipt.json are present")
        failure = read_json(failure_file)
        return {"state": "technical_failure", "detail": str(
            failure.get("error") or failure.get("detail") or failure.get("reason") or "see failure.json")}
    if not receipt_file.exists():
        if (folder / "started.json").exists():
            return {"state": "incomplete"}
        return {"state": "omitted" if ended else "not_launched"}

    receipt = read_json(receipt_file)
    if set(receipt) != {"blind_id", "status", VALUE, PROB}:
        raise ValueError("unexpected receipt fields")
    ident, status = receipt["blind_id"], receipt["status"]
    if not isinstance(ident, str) or not ident.strip():
        raise ValueError("missing receipt ID")
    if not row["pilot_row"] and ident != row["key"]:
        raise ValueError("receipt ID differs from the panel key")
    if status == "技术失败":
        return {"state": "technical_failure", "status": status, "blind_id": ident}
    if status not in ("正常", "结构异常告警"):
        raise ValueError("unrecognized receipt status")
    audit = read_json(folder / "qc" / "audit.json")
    provenance = read_json(folder / "provenance.json")
    if read_json(folder / "qc" / "receipt.json") != receipt or provenance["blind_id"] != ident:
        raise ValueError("QC receipt or provenance ID disagrees with published receipt")
    reused = recompute_job is None and bool(row["pilot_row"]) and folder.name == "default"
    if reused:
        if provenance["source"] != "pilot" or provenance["pilot_row"] != int(row["pilot_row"]):
            raise ValueError("pilot row or provenance source differs from panel")
    elif provenance["source"] != "calibration" or provenance["mode"] != folder.name:
        raise ValueError("calibration provenance mode or source differs from panel")
    if recompute_job is not None and provenance.get("job_id") != recompute_job:
        raise ValueError("recomputed prediction job ID differs from the run manifest")
    options = provenance["options"]
    if expected_options is not None:
        wanted = [*expected_options, *(["--use_potentials"] if folder.name == "potentials" else [])]
        if options != wanted:
            raise ValueError("mode options disagree with frozen run manifest")
    elif not isinstance(options, list) or ("--use_potentials" in options) != (folder.name == "potentials"):
        raise ValueError("mode options disagree with directory")
    for name in ARTIFACTS:
        expected = audit["source_sha256"][name]
        if sha256((folder / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"digest mismatch for {name}")
    spec = read_json(folder / "candidate.yaml")
    if [item["ligand"]["smiles"] for item in spec["sequences"] if "ligand" in item] != [row["smiles"]]:
        raise ValueError("candidate input SMILES differs from panel")
    raw = read_json(folder / "affinity_candidate.json")
    value, probability = finite(raw[VALUE]), finite(raw[PROB])
    if value != finite(receipt[VALUE]) or probability != finite(receipt[PROB]) or not 0 <= probability <= 1:
        raise ValueError("raw affinity disagrees with receipt or probability range")
    distance = finite(audit["asp93_asp289_dyad_min_angstrom"])
    vdw_ratio = finite(audit["min_protein_ligand_vdw_ratio"])
    if distance < 0 or vdw_ratio < 0:
        raise ValueError("negative geometry measurement")
    measurements = {key: boolean(audit["posebusters"][label]) for key, label in PB.items()}
    measurements.update(
        stereo=boolean(audit["stereochemistry_preserved"]), vdw=vdw_ratio >= 0.75, dyad=distance <= 4.5)
    centers = {**audit["tetrahedral_centers"], **audit["double_bonds"]}
    mismatches = [f"{name}({v['template']}→{v['pose']})" for name, v in centers.items()
                  if v["template"] != v["pose"]]
    if measurements["stereo"] != (not mismatches):
        raise ValueError("stereo observations disagree with audit flag")
    failed = [gate for gate in GATES if not measurements[gate]]
    geometry = not failed
    if geometry != (status == "正常"):
        raise ValueError("gates disagree with checker status")
    pic50 = 6 - value
    return dict(state="observed", source=provenance["source"], blind_id=ident,
                input_sha256=audit["source_sha256"]["candidate.yaml"], status=status, **measurements,
                predicted_pic50=pic50, probability=probability, min_vdw_ratio=vdw_ratio,
                dyad_angstrom=distance, geometry=geometry, proxy_ge_7=pic50 >= 7,
                probability_ge_half=probability >= 0.5, gated_hit=geometry and pic50 >= 7 and probability >= 0.5,
                failed_gates="|".join(failed), specified_stereo_count=len(centers),
                stereo_mismatches="|".join(mismatches))


def read_panel(path):
    required = {"key", "role", "smiles", "pilot_row", "ic50_nm", "source"}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError("panel requires columns " + ", ".join(sorted(required)))
        rows = list(reader)
    keys = set()
    for row in rows:
        key = row["key"]
        if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", key) or key in keys:
            raise ValueError(f"invalid or duplicate panel key {key!r}")
        keys.add(key)
        measured = row["ic50_nm"].strip()
        row["measured"] = finite(float(measured)) if measured else None
        if measured and (row["measured"] <= 0 or row["role"] == "pilot" or row["pilot_row"]):
            raise ValueError(f"invalid exact control IC50 for {key}")
    if not rows:
        raise ValueError("empty calibration panel")
    return rows


def binom_cdf(k, n, p):
    return sum(math.comb(n, j) * p**j * (1-p)**(n-j) for j in range(k+1))


def upper_limit(k, n):
    if k == n:
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(56):
        middle = (low + high) / 2
        if binom_cdf(k, n, middle) > 0.025:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def matched_counts(rows, field):
    counts = Counter((r["default_" + field], r["potentials_" + field]) for r in rows if r["pair"] == "matched")
    up, down = counts[False, True], counts[True, False]
    n = up + down
    return dict(matched=sum(counts.values()), both_pass=counts[True, True], both_fail=counts[False, False],
                default_only=down, potentials_only=up, discordant=n,
                exact_mcnemar_p=(min(1.0, 2 * binom_cdf(min(up, down), n, 0.5)) if n else None),
                potentials_share_among_discordant=(up / n if n else None),
                exact_95pct_ci_share=([1 - upper_limit(down, n), upper_limit(up, n)] if n else None))


def observations(panel, root, expected_options, ended, recompute_job):
    rows = []
    for compound in panel:
        key = compound["key"]
        measured = compound["measured"]
        row = {**{f: compound[f] for f in ("key", "role", "pilot_row", "ic50_nm", "source")},
               "known_sub100_nm": measured < 100 if measured is not None else None}
        for mode in MODES:
            try:
                mode_data = inspect_mode(root / key / mode, compound, expected_options, ended, recompute_job)
            except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
                mode_data = {"state": "invalid_evidence", "detail": str(exc)}
            row.update({f"{mode}_{field}": mode_data.get(field) for field in MODE_FIELDS})
        row["pair"] = "unavailable"
        if all(row[f"{mode}_state"] == "observed" for mode in MODES):
            identity = ("input_sha256", "blind_id")
            row["pair"] = "matched" if all(row["default_"+f] == row["potentials_"+f] for f in identity) else "identity_mismatch"
        matched = row["pair"] == "matched"
        for field in NUMERIC:
            row["delta_" + field] = row["potentials_" + field] - row["default_" + field] if matched else None
        for field in ENDPOINTS:
            if matched:
                before, after = row["default_" + field], row["potentials_" + field]
                change = ("gain" if after else "loss") if before != after else ("both_pass" if before else "both_fail")
            else:
                change = None
            row["change_" + field] = change
        rows.append(row)
    return rows


def summary(rows):
    groups = {"panel": rows, "known_sub100_nm": [r for r in rows if r["known_sub100_nm"] is True]}
    return dict(
        definitions={"predicted_pic50": "Boltz proxy 6 - affinity_pred_value", "proxy_ge_7": "proxy >= 7",
                     "gated_hit": "all required geometry gates, probability >= 0.5 and proxy >= 7",
                     "geometry": "dyad <= 4.5 Å; minimum vdW ratio >= 0.75; specified stereo preserved; "
                                 "PoseBusters sanitization, bond lengths and internal clash pass. Bond angles are advisory.",
                     "known_sub100_nm": "exact measured human BACE1 biochemical IC50 < 100 nM",
                     "delta": "potentials minus default", "scope": "descriptive calibration of the selected panel",
                     "missing": "A missing start is not_launched in a live run or omitted in a closed run. An "
                                "incomplete, omitted, unlaunched, technical or invalid arm is excluded from pairs.",
                     "inference": "two-sided exact conditional McNemar test; Clopper-Pearson 95% interval for "
                                  "potentials-only share among discordant pairs; no discordant pairs gives null. "
                                  "Endpoints are descriptive; no multiple-comparison correction."},
        panel_size=len(rows), mode_states={m: dict(Counter(r[m+"_state"] for r in rows)) for m in MODES},
        pairs=dict(Counter(r["pair"] for r in rows)),
        groups={name: dict(planned=len(group), endpoints={e: matched_counts(group, e) for e in ENDPOINTS})
                for name, group in groups.items()})


def write_atomic(path, writer):
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            writer(stream)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", required=True, type=Path)
    parser.add_argument("--run-root", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--run-ended", action="store_true",
                        help="scheduler confirmed termination; classify unlaunched arms as omitted")
    args = parser.parse_args()
    if not args.run_root.is_dir():
        parser.error("--run-root must name an existing calibration run directory")
    ended = args.run_ended or (args.run_root / "finished.json").is_file()
    panel_digest = sha256(args.panel.read_bytes()).hexdigest()
    manifest_path = args.run_root / "manifest.json"
    manifest = read_json(manifest_path) if manifest_path.is_file() else None
    if manifest is not None and manifest["panel_sha256"] != panel_digest:
        parser.error("panel digest differs from the run manifest")
    pilot_defaults_reused = manifest.get("pilot_defaults_reused", True) if manifest else True
    if type(pilot_defaults_reused) is not bool:
        parser.error("manifest pilot_defaults_reused must be a boolean")
    recompute_job = None
    if not pilot_defaults_reused:
        recompute_job = manifest.get("slurm_job_id")
        if not isinstance(recompute_job, str) or not recompute_job.strip():
            parser.error("recomputed predictions require a Slurm job ID in the run manifest")
        options = manifest.get("options")
        if (not isinstance(options, list) or not options or not all(isinstance(v, str) for v in options)
                or "--use_potentials" in options):
            parser.error("recomputed predictions require the default options in the run manifest")
    rows = observations(read_panel(args.panel), args.run_root, manifest["options"] if manifest else None,
                        ended, recompute_job)
    result = summary(rows)
    result.update(panel_sha256=panel_digest, run_ended=ended, pilot_defaults_reused=pilot_defaults_reused,
                  recompute_slurm_job_id=recompute_job,
                  run_manifest_sha256=sha256(manifest_path.read_bytes()).hexdigest() if manifest else None)
    output = args.output_dir or args.run_root / "report"
    output.mkdir(parents=True, exist_ok=True)

    def write_rows(stream):
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    write_atomic(output / "paired_compounds.csv", write_rows)
    write_atomic(output / "paired_summary.json", lambda f: f.write(json.dumps(result, ensure_ascii=False,
                                                                                indent=2, allow_nan=False) + "\n"))
    print(f"Matched {result['pairs'].get('matched', 0)}/{len(rows)} pairs. Reports in {output}")


if __name__ == "__main__":
    main()
