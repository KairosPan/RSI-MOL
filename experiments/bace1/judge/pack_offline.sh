#!/usr/bin/env bash
# Pack the local, already installed x86_64 Linux WSL stack. No package resolution.
set -euo pipefail
source_dir=${1:?WSL benchmark directory required}
output_dir=${2:?output directory required}
mkdir -p "$output_dir"

runtime="$output_dir/bace1-linux-runtime.tar.gz"
models="$output_dir/bace1-models.tar"
if [[ -e "$runtime" || -e "$models" ]]; then
    echo "Use a new output directory to avoid replacing an existing artifact." >&2
    exit 1
fi
tar --dereference --hard-dereference \
    --transform='s,^cpython-3.11.18-linux-x86_64-gnu,python,' \
    --transform='s,^site-packages,packages,' \
    --transform='s,^posebusters-0.6.5-addon,addon,' \
    -cf - \
    -C "$source_dir/env-work/python" cpython-3.11.18-linux-x86_64-gnu/bin/python3.11 cpython-3.11.18-linux-x86_64-gnu/lib \
    -C "$source_dir/env-work/venv/lib/python3.11" site-packages \
    -C "$source_dir" posebusters-0.6.5-addon \
    | pigz -4 -p 4 > "$runtime.part"
mv "$runtime.part" "$runtime"
tar --hard-dereference -cf "$models.part" -C "$source_dir/model" \
    boltz2_aff.ckpt boltz2_conf.ckpt mols.tar
mv "$models.part" "$models"
cd "$output_dir"
sha256sum bace1-linux-runtime.tar.gz bace1-models.tar > SHA256SUMS
