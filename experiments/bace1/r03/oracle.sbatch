#!/bin/bash
#SBATCH --job-name=bace1-r03-external
#SBATCH --partition=dgx-b200
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus=1
#SBATCH --cpus-per-task=28
#SBATCH --mem=224G
#SBATCH --time=03:00:00
#SBATCH --no-requeue
#SBATCH --output=r03-%j.log
set -euo pipefail
umask 077
cd -- "${SLURM_SUBMIT_DIR:?Submit from the private R03 directory containing oracle.py}"
exec python3 -B oracle.py "$@"
