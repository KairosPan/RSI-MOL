#!/bin/bash
#SBATCH --job-name=bace1-calibration
#SBATCH --partition=b200-mig90
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus=1
#SBATCH --cpus-per-task=14
#SBATCH --mem=112G
#SBATCH --time=00:29:00
#SBATCH --no-requeue
#SBATCH --output=calibration-%j.log

set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private calibration directory containing run.py}"
exec python3 -B run.py --judge "${1:?Pass the staged judge directory}" \
    --panel "${2:?Pass the private CSV panel}" --output "${3:?Pass a new output directory}" --jobs "${4:-3}"
