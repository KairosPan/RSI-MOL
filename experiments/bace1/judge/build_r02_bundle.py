"""Pack the frozen r02 pools and the small Betty overlay for a private Globus upload."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
RUN_ID = "20261129-v0001-stratified-r02"
PARTITIONS = ("dgx-b200", "b200-mig90")


def encode(record):
    return (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")


def verified(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"File differs from the freeze: {path.name}")
    return data


def build(pools, receipt_hash, output):
    receipt = json.loads(verified(pools / "registration.json", receipt_hash))
    if receipt["run_id"] != RUN_ID or (receipt["pilot_n"], receipt["formal_n"]) != (100, 500):
        raise ValueError("Unexpected round or pool sizes")
    verified(pools / "manifest.json", receipt["manifest_sha256"])
    verified(HERE.parent / "protocol-stratified-r02.md", receipt["preregistration_sha256"])
    pilot_plan = (HERE.parent / "r02-pilot-baseline.md").read_bytes()
    payload = {"r02-pilot-baseline.md": pilot_plan}
    common = dict(schema="bace1-round-registration-v1", round="r02", run_id=RUN_ID,
                  pool_manifest_sha256=receipt["manifest_sha256"], preregistration_sha256=receipt["preregistration_sha256"],
                  arm_plan_sha256=sha256((HERE.parent / "r02-rsi-arm.md").read_bytes()).hexdigest(),
                  initial_arms=["rsi"], pilot_policy="measure_only", pilot_plan_sha256=sha256(pilot_plan).hexdigest())
    for name, source_key, field in (("pilot.csv", "pilot_csv_sha256", "pilot_sha256"),
                                    ("formal.csv", "formal_sha256", "formal_sha256"),
                                    ("candidates.csv", "public_sha256", "public_sha256")):
        common[field] = receipt[source_key]
        payload[name] = verified(pools / name, common[field])
    hashes = {}
    for partition in PARTITIONS:
        filename = "registration-" + partition + ".json"
        payload[filename] = encode(dict(common, partition=partition))
        hashes[partition] = sha256(payload[filename]).hexdigest()
    for name in ("run_judge_r02.py", "betty_r02.sbatch", "finish_r02.sbatch"):
        data = (HERE / name).read_bytes()
        if name.endswith(".sbatch"):
            data = data.replace(b"\r\n", b"\n")
        payload[name] = data
    payload["calibration_runtime.py"] = verified(HERE.parent / "calibration/run.py",
        "d4fdfdac9a163cec203e7644b33ab39546e524d6df00a79d0aaa24238307eebb")
    for name, expected in (("check_pilot.py", "fb5c3ff6704ad653166d18e04da57c51c4d403f36b0ce3afb25d184145efda04"),
                           ("score_trace.py", "bf288940d0eb31538e9f7aef14d76ef0877dff863d25b520482d1d9fbc003c55")):
        payload["scoring/" + name] = verified(HERE / name, expected)
    payload["SHA256SUMS"] = "".join(f"{sha256(data).hexdigest()}  {name}\n"
                                    for name, data in sorted(payload.items())).encode("ascii")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temporary = Path(directory) / "bundle.zip"
        with zipfile.ZipFile(temporary, "w") as archive:
            for name, data in sorted(payload.items()):
                info = zipfile.ZipInfo(name, date_time=(2026, 11, 29, 0, 0, 0))
                info.external_attr = 0o600 << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None or any(archive.read(k) != v for k, v in payload.items()):
                raise ValueError("Round-trip validation of staged archive failed")
        bundle_hash = sha256(temporary.read_bytes()).hexdigest()
        if output.exists():
            verified(output, bundle_hash)
        else:
            temporary.rename(output)
    return {"run_id": RUN_ID, "bundle_sha256": bundle_hash, "registration_sha256": hashes,
            "pool_receipt_sha256": receipt_hash, "zip_members": sorted(payload)}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("pools", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--pool-registration-sha256", required=True)
    args = cli.parse_args()
    print(encode(build(args.pools, args.pool_registration_sha256, args.output)).decode("ascii"), end="")
