#!/bin/bash
# Verify a deployed R03 package on Betty, and submit the single new-only GPU job.
set -euo pipefail
umask 077
mode=${1:?Pass preflight or submit}
freeze_hash=${2:?Pass the independently recorded frozen manifest SHA-256}
[[ $# == 2 && ( $mode == preflight || $mode == submit ) && $freeze_hash =~ ^[a-f0-9]{64}$ ]]
cd -- "$(dirname -- "$0")"
sha256sum --strict --check SHA256SUMS
printf '%s  %s\n' "$freeze_hash" pools/manifest.json | sha256sum --strict --check -

project=/vast/projects/lishen/shenlab-deidentified/pananyu
judge="$project/bace1-v0001-mig90-20261128/judge"
r02="$project/bace1-rsi-20261129-r02"
old_results="$r02/results/20261129-v0001-stratified-r02/formal"
runner_hash=fa45421c8f1ecb22e558c2a505d4d7bf674e032828f69f4c51ff8e13d1627f36
overlay=
while IFS= read -r -d '' runner; do
    dir=$(dirname -- "$runner")
    if [[ -f "$dir/formal.csv" && -f "$dir/registration-dgx-b200.json" ]] &&
       [[ $(sha256sum "$runner" | cut -d ' ' -f 1) == "$runner_hash" ]]; then
        overlay=$dir
        break
    fi
done < <(find "$r02" -maxdepth 3 -type f -name run_judge_r02.py -print0)
[[ -n "$overlay" && -f "$old_results/completion.json" && -f "$judge/SHA256SUMS" ]]
args=(--judge "$judge" --r02 "$overlay" --old-results "$old_results"
      --freeze "$PWD/pools" --freeze-sha256 "$freeze_hash" --output "$PWD/results")
exec 9>.submit.lock
flock -x 9
if [[ $mode == submit && -f gpu-job-id ]]; then
    echo "R03 was already submitted as $(cat gpu-job-id)"
    exit 0
fi
python3 -B oracle.py "${args[@]}" --preflight
if [[ $mode == submit ]]; then
    mkdir -p -- billing
    month=$(TZ=America/New_York date +%Y-%m-01)
    evidence=$(mktemp "billing/balance-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
    parcc_sreport.py --start "$month" --json > "$evidence"
    python3 -B oracle_balance.py "$evidence" lishen-shenlab-deidentified 3
    job=$(sbatch --parsable --account=lishen-shenlab-deidentified oracle.sbatch "${args[@]}")
    printf '%s\n' "$job" > gpu-job-id.part
    mv -- gpu-job-id.part gpu-job-id
    echo "R03 submitted: $job"
fi
