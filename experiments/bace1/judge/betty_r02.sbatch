#!/bin/bash
#SBATCH --job-name=bace1-r02-judge
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus=1
#SBATCH --no-requeue
#SBATCH --output=r02-%j.log

set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private directory containing the redraw runner}"
if [[ $# -lt 8 || $# -gt 9 ]]; then
    echo "Usage: sbatch [partition/resources/time] betty_r02.sbatch JUDGE REG REG_SHA PILOT FORMAL PUBLIC OUTPUT STAGE [JOBS]" >&2
    exit 2
fi
if [[ $4 == "-" ]]; then
    echo "The frozen pilot CSV is required" >&2
    exit 2
fi
args=(--judge "$1" --registration "$2" --registration-sha256 "$3" --pilot-pool "$4"
      --formal-pool "$5" --public-pool "$6" --output "$7" --stage "$8")
if [[ $# -eq 9 ]]; then
    args+=(--jobs "$9")
fi
exec python3 -B run_judge_r02.py "${args[@]}"
