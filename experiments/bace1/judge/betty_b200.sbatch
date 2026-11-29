#!/bin/bash
#SBATCH --job-name=bace1-v0001-mig90
#SBATCH --partition=b200-mig90
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus=1
#SBATCH --cpus-per-task=14
#SBATCH --mem=112G
#SBATCH --time=06:00:00
#SBATCH --output=betty-%j.log

set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private directory containing the extracted kit}"
exec python3 betty_b200.py "${1:?Pass the unique run ID, or the same ID to resume}" "${2:-2}" --archives "${3:-.}"
