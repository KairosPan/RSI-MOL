"""Derive the L4 deployment from the byte-frozen A100 notebook and payload."""

import argparse
import ast
import base64
import hashlib
import json
from pathlib import Path
import zipfile

from gpu_policy import GPU_PROFILES


HERE = Path(__file__).resolve().parent
VARIANT_NOTEBOOK = "bace1_l4_judge.ipynb"
VARIANT_PAYLOAD = "bace1-judge-l4-payload.zip"
VARIANT_LAUNCHER = "launch_l4_local.py"
BASE_PAYLOAD = "bace1-judge-payload.zip"
BASE_CELLS = "bace1_a100_judge.ipynb"
BASE_LAUNCHER = "launch_a100_local.py"
BASE_LAUNCHER_SHA = "485583c1d4bd4d33a791db8ae1d55d28f8883f76d54ce35ded4890509e17d31b"
L4_LOCK = "environment-lock-l4.json"


def sha(value):
    return hashlib.sha256(value).hexdigest()


def dump(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def frozen(path, expected):
    data = path.read_bytes()
    if sha(data) != expected:
        raise ValueError(f"Frozen A100 baseline hash differs: {path}")
    return data


def replace(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Could not unambiguously locate frozen source: {old[:80]!r}")
    return source.replace(old, new, 1)


def build_payload(directory, original_sha):
    original = directory / BASE_PAYLOAD
    frozen(original, original_sha)
    with zipfile.ZipFile(original) as archive:
        members = {item.filename: archive.read(item) for item in archive.infolist()}
    manifest = json.loads(members.pop("payload-manifest.json"))
    old_hashes = {name: sha(content) for name, content in sorted(members.items())}
    if old_hashes != manifest["files"]:
        raise ValueError("Frozen A100 payload members differ from their receipt")

    policy = (HERE / "gpu_policy.py").read_bytes()
    lock = json.loads(members.pop("environment-lock.json"))
    lock.update(allowed_gpu=["NVIDIA L4"], gpu_profile=GPU_PROFILES["L4"])
    members[L4_LOCK] = dump(lock)
    members["gpu_policy.py"] = policy

    runner = members["run_judge.py"].decode()
    runner = replace(runner, "from datetime import datetime, timezone\n", """from datetime import datetime, timezone

if __package__:
    from .gpu_policy import gpu_matches
else:
    from gpu_policy import gpu_matches
""")
    runner = replace(runner, "environment-lock.json", L4_LOCK)
    runner = replace(runner, "HELPERS = {\n", f'HELPERS = {{\n    "gpu_policy.py": "{sha(policy)}",\n')
    runner = replace(runner, '    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))\n',
                     '    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))\n    profile = lock["gpu_profile"]\n')
    runner = replace(runner, '                   "gpu": gpu.name,\n',
                     '                   "gpu": gpu.name, "gpu_family": profile["family"],\n')
    runner = replace(
        runner,
        '''            environment["architecture"] != "x86_64" or "A100" not in gpu.name or
            environment["compute_capability"] != [8, 0] or gpu.total_memory < 38 * 1024**3):
        raise ValueError(f"Environment differs from the BACE1 A100 lock: {environment}")''',
        '''            environment["architecture"] != "x86_64" or not gpu_matches(
                profile, gpu.name, gpu.total_memory, environment["compute_capability"])):
        raise ValueError(f"Environment differs from the BACE1 {profile['family']} lock: {environment}")''',
    )
    runner = replace(runner, "return with a fresh matching A100", "return with a fresh matching GPU")
    members["run_judge.py"] = runner.encode()

    merger = members["merge_shards.py"].decode()
    merger = replace(merger, "from check_pilot import check_pilot\n",
                     "from check_pilot import check_pilot\nfrom gpu_policy import gpu_matches\n")
    merger = replace(
        merger,
        '    require("A100" in manifest["environment"]["gpu"], "expected A100")',
        '''    environment = manifest["environment"]
    profile = load(Path(__file__).with_name("environment-lock-l4.json"))["gpu_profile"]
    require(environment.get("gpu_family") == profile["family"] and gpu_matches(
        profile, environment.get("gpu"), environment.get("gpu_memory_bytes"),
        environment.get("compute_capability")), "shard does not conform to the frozen GPU profile")''',
    )
    members["merge_shards.py"] = merger.encode()
    (HERE / L4_LOCK).write_bytes(members[L4_LOCK])
    (HERE / "run_judge_l4.py").write_bytes(members["run_judge.py"])
    for name, content in members.items():
        if name.endswith(".py"):
            compile(content, name, "exec")
    hashes = {name: sha(content) for name, content in sorted(members.items())}
    members["payload-manifest.json"] = dump({"scope": "private BACE1 L4 evaluator payload", "files": hashes})
    output = directory / VARIANT_PAYLOAD
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(members.items()):
            entry = zipfile.ZipInfo(name, date_time=(2026, 11, 28, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, content)
    return output.read_bytes(), hashes


def embedded_inputs(launcher, payload):
    tree = ast.parse(launcher)
    names = {"CONTENT", "FROZEN", "ARCHIVE_BYTES", "PARTS", "MANIFEST", "REASSEMBLER", "NOTEBOOK",
             "frozen_read", "locate", "publish_link", "stage_complete_archive", "stage_inputs"}
    source = []
    for item in tree.body:
        if isinstance(item, (ast.Import, ast.ImportFrom)):
            source.append(ast.get_source_segment(launcher, item))
        if ((isinstance(item, ast.Assign) and item.targets[0].id in names) or
                (isinstance(item, ast.FunctionDef) and item.name in names)):
            source.append(ast.get_source_segment(launcher, item))
    staging = replace("\n\n".join(source), BASE_PAYLOAD, VARIANT_PAYLOAD)
    reassembler = frozen(HERE / "reassemble_transfer.py", "865c03c4ed6cc0333680870a588ac73d7272bf884fe0e38a15294c8ad8609d9f")
    encoded_payload = binary_literal(payload)
    encoded_reassembler = binary_literal(reassembler)
    return staging + f"""

def provide_embedded(path, encoded, expected):
    if not path.exists() and not path.is_symlink():
        data = base64.b64decode(encoded, validate=True)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Embedded asset differs: {{path.name}}")
        part = path.with_name(path.name + "." + uuid4().hex + ".part")
        part.write_bytes(data)
        try:
            publish_link(part, path)
        finally:
            part.unlink(missing_ok=True)


def upload_sizes(paths):
    for path in paths:
        try:
            if path.is_file() and not path.is_symlink():
                yield path.stat().st_size
        except FileNotFoundError:
            continue


def wait_for_native_inputs(root, content):
    from time import sleep

    search = (root / PARTS, content / PARTS, content / "transfer-parts-96m", content)
    previous = None
    while True:
        received = {{name: tuple(upload_sizes((root / name, content / name))) for name in ARCHIVE_BYTES}}
        missing = {{name for name, size in ARCHIVE_BYTES.items() if size not in received[name]}}
        if not missing:
            return
        if not any(received.values()) and not any(
                any(directory.glob("bace1-*.part*")) for directory in search):
            raise FileNotFoundError("Upload the two frozen archives or the transfer manifest and split parts using Colab Files")
        try:
            manifest_path = locate(MANIFEST, *search)
        except FileNotFoundError:
            manifest_path = None
        ready = total = 0
        if manifest_path is not None and manifest_path.stat().st_size == 20639:
            files = json.loads(frozen_read(manifest_path, MANIFEST))["files"]
            parts = [part for entry in files if entry["name"] in missing for part in entry["parts"]]
            total = len(parts)
            for part in parts:
                try:
                    source = locate(part["name"], *search)
                    ready += source.stat().st_size == part["bytes"]
                except FileNotFoundError:
                    continue
            if ready == total:
                return
        progress = (ready, total, tuple((name, received[name]) for name in sorted(missing)))
        if progress != previous:
            print(f"Waiting for native uploads: {{ready}}/{{total or '?'}} split parts sized correctly; "
                  f"archive sizes observed {{dict(progress[2])}}", flush=True)
            previous = progress
        sleep(10)


import base64
BUNDLE_ROOT.mkdir(parents=True, exist_ok=True)
provide_embedded(BUNDLE_ROOT / {VARIANT_PAYLOAD!r}, {encoded_payload},
                 HASHES[{VARIANT_PAYLOAD!r}])
if not MERGE_ONLY and not USE_PRIVATE_DRIVE:
    wait_for_native_inputs(BUNDLE_ROOT, CONTENT)
    reassembler_override = globals().get("REASSEMBLER_OVERRIDE")
    if reassembler_override is None:
        reassembler_override = BUNDLE_ROOT / REASSEMBLER
        provide_embedded(reassembler_override, {encoded_reassembler},
                         FROZEN[REASSEMBLER])
    stage_inputs(BUNDLE_ROOT, CONTENT, reassembler_override)
"""


def binary_literal(data):
    encoded = base64.b64encode(data).decode()
    return "(\n" + "\n".join(f"    {encoded[start:start + 96]!r}"
                            for start in range(0, len(encoded), 96)) + "\n)"


def build_notebook(original, bundle_hashes, local_stage):
    notebook = json.loads(original)
    notebook["metadata"]["colab"]["gpuType"] = "L4"
    for cell in notebook["cells"]:
        text = "".join(cell["source"])
        if cell["id"] == "execute":
            cell["metadata"]["cellView"] = "form"
            text = replace(text, '"A100" not in card[0] or int(card[0].rsplit(",", 1)[1]) < 38912',
                           'card[0].rsplit(",", 1)[0].strip() not in ("NVIDIA L4", "L4") '
                           'or int(card[0].rsplit(",", 1)[1]) < 22000')
            text = replace(text, "Select a full NVIDIA A100 (40 GB or 80 GB) Colab runtime",
                           "Select a full NVIDIA L4 Colab runtime with at least 22000 MiB")
            prefix, _, tail = text.partition("\nHASHES = ")
            text = prefix + "\nHASHES = " + repr(bundle_hashes) + "\n" + local_stage + "\n" + tail.split("\n", 1)[1]
        elif cell["id"] == "bootstrap":
            text = replace(text, BASE_PAYLOAD, VARIANT_PAYLOAD)
            text = replace(text, "environment-lock.json", L4_LOCK)
        elif cell["id"] == "settings":
            text = replace(text, 'CHECKPOINT_ROOT = BUNDLE_ROOT / "checkpoints"',
                           'CHECKPOINT_ROOT = BUNDLE_ROOT / "checkpoints-l4"')
            text = replace(text, "USE_PRIVATE_DRIVE = True", "USE_PRIVATE_DRIVE = False")
        elif cell["id"] == "intro":
            text = """# 人源 BACE1 4DJX · L4 私有裁判

选择完整 NVIDIA L4。使用 Colab Files 将两个原始整包上传到 `/content`。也可将冻结的 107 个分卷与配套清单上传到 `/content` 或 `/content/transfer-parts-v1`。科学小包内置于此笔记本。上传完成后运行全部单元。默认使用已有临时文件，无需挂载 Drive。

先导为 100 个分子，单卡默认并行两个分子。多个 worker 必须匹配具体的 L4 型号、显存、驱动、CUDA 与软件锁。按阶段保存 `checkpoints-l4` 下的完整检查点，恢复时保持原分片与环境。形式化运行须先获得通过门槛的 L4 先导。
"""
        if cell["id"] != "execute":
            text = text.replace("A100", "L4")
        if cell["cell_type"] == "code":
            compile(text, cell["id"], "exec")
        cell["source"] = text.splitlines(keepends=True)
    return dump(notebook)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-directory", type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads((HERE / "launch_preparation_receipt.json").read_bytes())
    original_notebook = frozen(HERE / BASE_CELLS, baseline["notebook_sha256"])
    original_launcher = frozen(HERE / BASE_LAUNCHER, BASE_LAUNCHER_SHA).decode()
    payload, members = build_payload(args.bundle_directory, baseline["bundle_sha256"][BASE_PAYLOAD])
    hashes = {name: value for name, value in baseline["bundle_sha256"].items() if name != BASE_PAYLOAD}
    hashes[VARIANT_PAYLOAD] = sha(payload)
    notebook = build_notebook(original_notebook, hashes, embedded_inputs(original_launcher, payload))
    (HERE / VARIANT_NOTEBOOK).write_bytes(notebook)
    launcher = replace(original_launcher, BASE_CELLS, VARIANT_NOTEBOOK)
    launcher = replace(launcher, baseline["notebook_sha256"], sha(notebook))
    launcher = replace(launcher, BASE_PAYLOAD, VARIANT_PAYLOAD).replace("A100", "L4")
    launcher = replace(launcher, "    stage_inputs(ROOT, CONTENT, args.reassembler)\n",
                       '    scope["REASSEMBLER_OVERRIDE"] = args.reassembler\n')
    compile(launcher, VARIANT_LAUNCHER, "exec")
    (HERE / VARIANT_LAUNCHER).write_bytes(launcher.encode())
    receipt = {
        "scope": "BACE1 4DJX frozen L4 launch derived from the A100 baseline", "status": "not_launched",
        "gpu_profile": GPU_PROFILES["L4"], "base_notebook_sha256": baseline["notebook_sha256"],
        "base_payload_sha256": baseline["bundle_sha256"][BASE_PAYLOAD],
        "notebook_sha256": sha(notebook), "launcher_sha256": sha(launcher.encode()),
        "bundle_sha256": hashes,
        "bundle_bytes": {name: (args.bundle_directory / name).stat().st_size for name in hashes},
        "payload_manifest": {"files": members},
    }
    (HERE / "l4_launch_preparation_receipt.json").write_bytes(dump(receipt))
    for name, value in ((VARIANT_NOTEBOOK, sha(notebook)), (VARIANT_LAUNCHER, sha(launcher.encode())),
                        (VARIANT_PAYLOAD, hashes[VARIANT_PAYLOAD])):
        print(value, name)


if __name__ == "__main__":
    main()
