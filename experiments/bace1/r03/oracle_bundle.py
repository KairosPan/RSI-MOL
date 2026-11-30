"""Package only the frozen, unlabeled judge inputs and R03 launcher for Betty."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
RUN = "20261129-v0001-mixed-r03"


def build(output, freeze=None, freeze_sha256=None):
    if (freeze is None) != (freeze_sha256 is None):
        raise ValueError("Provide a pool freeze with its independent SHA-256 or build a code-only staging package")
    files = {name: (HERE / name).read_bytes()
             for name in ("oracle.py", "oracle.sbatch", "oracle_betty.sh", "oracle_evidence.py", "oracle_balance.py")}
    if freeze is not None:
        raw = (freeze / "manifest.json").read_bytes()
        manifest = json.loads(raw)
        if (sha256(raw).hexdigest() != freeze_sha256 or manifest.get("run_id") != RUN or
                manifest.get("counts") != dict(background=500, strong=20, weak=20, near=30, hop=30)):
            raise ValueError("Unexpected pool freeze")
        files["pools/manifest.json"] = raw
        for name, field in (("formal.csv", "formal_sha256"), ("new.csv", "new_sha256"), ("candidates.csv", "public_sha256")):
            data = (freeze / name).read_bytes()
            if sha256(data).hexdigest() != manifest[field]:
                raise ValueError(f"Frozen file changed: {name}")
            files["pools/" + name] = data
    files["SHA256SUMS"] = "".join(f"{sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())).encode()
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        partial = Path(tmp) / "stage.zip"
        with zipfile.ZipFile(partial, "w") as z:
            for name, data in sorted(files.items()):
                entry = zipfile.ZipInfo(name, date_time=(2026, 11, 29, 0, 0, 0))
                entry.external_attr = (0o700 if name.endswith(".sh") else 0o600) << 16
                z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(partial) as z:
            if any(z.read(name) != content for name, content in files.items()):
                raise ValueError("Archive differs from its sources")
        digest = sha256(partial.read_bytes()).hexdigest()
        if output.exists():
            if sha256(output.read_bytes()).hexdigest() != digest:
                raise FileExistsError(f"Existing package differs: {output}")
        else:
            # Publish without replacing another owner's or concurrent build.
            import os
            if os.name == "nt":
                partial.rename(output)
            else:
                os.link(partial, output)
    return dict(package=output.name, sha256=digest, contains_frozen_inputs=freeze is not None, members=sorted(files))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("--freeze", type=Path)
    cli.add_argument("--freeze-sha256")
    args = cli.parse_args()
    print(json.dumps(build(args.output, args.freeze, args.freeze_sha256), indent=2))
