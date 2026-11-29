#!/bin/bash
#SBATCH --job-name=bace1-cal-report
#SBATCH --partition=genoa-std-mem
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=00:05:00
#SBATCH --no-requeue
#SBATCH --output=cal-report-%j.log

set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private calibration directory}"
gpu_job=${1:?Pass the finished GPU job ID}
judge=${2:?Pass the frozen judge directory}
panel=${3:?Pass the calibration panel CSV}
results=${4:?Pass the results directory}
sacct -X -n -P -j "$gpu_job" -o JobIDRaw,State,ElapsedRaw,Start,End,ExitCode,AllocTRES > accounting.txt
cat accounting.txt
if [[ -f "$results/manifest.json" ]]; then
    if ! python3 -B run.py --judge "$judge" --panel "$panel" --output "$results" --qc-only > cpu-qc.log 2>&1; then
        cat cpu-qc.log >&2
    fi
fi
if [[ ! -d "$results" ]]; then
    echo "No GPU run directory was created. Inspect the GPU job log." >&2
    exit 1
fi
python3 -B report.py --panel "$panel" --run-root "$results" --run-ended
python3 -m zipfile -c calibration-report.zip "$results/report/paired_compounds.csv" "$results/report/paired_summary.json" accounting.txt
sha256sum calibration-report.zip "$results/report/paired_compounds.csv" "$results/report/paired_summary.json" > report.sha256
