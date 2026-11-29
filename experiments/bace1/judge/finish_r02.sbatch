#!/bin/bash
#SBATCH --job-name=bace1-r02-archive
#SBATCH --partition=genoa-std-mem
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=00:15:00
#SBATCH --no-requeue
#SBATCH --output=r02-archive-%j.log
set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private r02 directory}"
gpu_job=${1:?Pass the GPU job ID}
stage=${2:?Pass pilot or formal}
result_dir=${3:?Pass the absolute stage output directory}
[[ $gpu_job =~ ^[0-9]+$ && ( $stage == pilot || $stage == formal ) ]]
[[ $(basename "$result_dir") == "$stage" ]]
release_dir="$PWD/return-$gpu_job-$stage"
mkdir -p "$release_dir"
sacct -X -n -P -j "$gpu_job" -o JobIDRaw,State,ElapsedRaw,Start,End,ExitCode,AllocTRES > "$release_dir/accounting.txt"
cat "$release_dir/accounting.txt"
if [[ ! -f "$result_dir/completion.json" ]]; then
    echo "Stage has no completion seal; raw checkpoints remain in $result_dir."
    exit 1
fi
python3 -I -B - "$stage" "$result_dir" "$release_dir" <<'PYTHON'
import hashlib
import json
from pathlib import Path
import sys
import zipfile

stage, source, output = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
seal = json.loads((source / "completion.json").read_bytes())
expected = {"pilot": 100, "formal": 500}[stage]
manifest = json.loads((source / "manifest.json").read_bytes())
roster_raw = (source / "roster.txt").read_bytes()
roster = roster_raw.decode("utf-8").splitlines()
receipts_raw = (source / "receipts.jsonl").read_bytes()
lines = receipts_raw.decode("utf-8").splitlines()
if (seal["complete_n"] != expected
        or manifest["stage"] != stage or len(roster) != expected or len(set(roster)) != expected
        or [json.loads(line)["blind_id"] for line in lines] != roster
        or manifest["roster_sha256"] != hashlib.sha256(roster_raw).hexdigest()
        or seal["manifest_sha256"] != hashlib.sha256((source / "manifest.json").read_bytes()).hexdigest()
        or seal["receipts_sha256"] != hashlib.sha256(receipts_raw).hexdigest()):
    raise ValueError("Stage does not match its completion seal")
if manifest["configuration"].get("pilot_policy") != "measure_only":
    raise ValueError("Stage belongs to a different pilot policy")
pilot = source if stage == "pilot" else source.parent / "pilot"
summary_raw = (pilot / "pilot_summary.json").read_bytes()
summary = json.loads(summary_raw)
if (summary.get("admission") != "completion_only" or summary["pilot_n"] != 100
        or type(summary["H"]) is not int or not 0 <= summary["H"] <= 100
        or summary["p0"] != summary["H"] / 100 or summary["duplicate_receipts"]):
    raise ValueError("Missing or inconsistent measured pilot rate")
if stage == "pilot":
    sys.path.insert(0, str(Path.cwd() / "scoring"))
    sys.path.insert(0, str(Path.cwd()))
    from run_judge_r02 import measure_pilot
    if summary != measure_pilot(roster, lines):
        raise ValueError("Pilot summary differs from scored receipts")
    print(json.dumps(summary, ensure_ascii=False))
else:
    if manifest.get("admission") != "completion_only" or manifest.get("p0") != summary["p0"]:
        raise ValueError("Formal stage differs from the observed pilot baseline")
    for field, name in (("pilot_summary_sha256", "pilot_summary.json"), ("pilot_manifest_sha256", "manifest.json"),
                        ("pilot_receipts_sha256", "receipts.jsonl")):
        if manifest[field] != hashlib.sha256((pilot / name).read_bytes()).hexdigest():
            raise ValueError("Formal stage cites different pilot evidence")
bundle = output / (stage + "-evidence.zip")
temporary = bundle.with_suffix(".part")
with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
    archive.write(output / "accounting.txt", "accounting.txt")
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Unexpected link in sealed stage: {path}")
        if path.is_file():
            archive.write(path, stage + "/" + path.relative_to(source).as_posix())
temporary.replace(bundle)
digest = hashlib.sha256()
with bundle.open("rb") as stream:
    for block in iter(lambda: stream.read(1048576), b""):
        digest.update(block)
(output / "SHA256SUMS").write_text(f"{digest.hexdigest()}  {bundle.name}\n", encoding="ascii")
print(f"{bundle.name}: {bundle.stat().st_size} bytes, SHA256 {digest.hexdigest()}")
PYTHON
