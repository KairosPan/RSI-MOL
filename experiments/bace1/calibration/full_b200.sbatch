#!/bin/bash
#SBATCH --job-name=bace1-cal10-full
#SBATCH --partition=dgx-b200
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus=1
#SBATCH --cpus-per-task=28
#SBATCH --mem=224G
#SBATCH --time=00:29:00
#SBATCH --no-requeue
#SBATCH --output=calibration-%j.log

set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private calibration directory}"
exec python3 -B run.py --full-b200 --judge "${1:?Pass the frozen judge directory}" \
    --panel "${2:?Pass the remaining panel}" --output "${3:?Pass a new output directory}" --jobs "${4:-4}"
