"""Split the frozen R04 800-molecule BACE1 pool into 3 scaffold-disjoint RSI-MOL campaigns.

No molecule, generic Bemis-Murcko scaffold, or medicinal-chemistry series crosses
between r04-camp1-dev, r04-camp2-val, and r04-camp3-test.

Outputs:
- tasks/<campaign>/task.md
- tasks/<campaign>/input/{candidates.csv, 4DJX_A.pdb, 4DJX_A.pdbqt, construct.fasta, pocket.json}
- tasks/<campaign>/check.py
- sealed/screening/<campaign>/oracle.json   (outside Lab's normal read sandbox)
- sealed/screening/split-manifest.json
"""
import csv
import hashlib
import json
import shutil
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from rdkit import Chem
from rdkit.Chem.Scaffolds import MurckoScaffold

RSI_ROOT = Path(r"C:\docking\RSI-MOL")
R04_DIR = Path(r"C:\docking\R04\sealed\bace1\20261129-v0001-mixed-r04")
TARGET_DIR = RSI_ROOT / "experiments" / "bace1" / "target"
TASKS_DIR = RSI_ROOT / "tasks"
SEALED_SCREENING = RSI_ROOT / "sealed" / "screening"

CAMPAIGNS = ("r04-camp1-dev", "r04-camp2-val", "r04-camp3-test")
QUERY_BUDGET = 50
SHORTLIST_SIZE = 10


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_hit(rec: dict) -> bool:
    if rec.get("status") not in ("ok", "正常"):
        return False
    val = rec.get("affinity_pred_value")
    prob = rec.get("affinity_probability_binary")
    if val is None or prob is None:
        return False
    q = 6.0 - float(val)
    return float(prob) >= 0.5 and q >= 7.0


def normalize_status(status: str) -> str:
    if status in ("ok", "正常"):
        return "ok"
    if status in ("structure_warning", "结构异常告警"):
        return "structure_warning"
    return "technical_failure"


def generic_scaffold(smiles: str) -> str:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"Invalid SMILES: {smiles}")
    core = MurckoScaffold.GetScaffoldForMol(mol)
    if core.GetNumAtoms() == 0:
        return "ACYCLIC"
    return Chem.MolToSmiles(MurckoScaffold.MakeScaffoldGeneric(core), isomericSmiles=False)


def build_task_md(campaign: str, pool_n: int) -> str:
    return f"""# Human BACE1 Scaffold-Disjoint Screening Campaign ({campaign})

## Goal

Screen the blinded candidate pool of {pool_n} molecules against human BACE1 (4DJX chain A) using the `screening` MCP tool within a budget of {QUERY_BUDGET} unique oracle queries. Discover Boltz-2 gated hits as early as possible (maximizing AUHC@{QUERY_BUDGET}), produce a ranked shortlist of up to {SHORTLIST_SIZE} queried molecules, and record evidence-grounded scientific memory proposals for subsequent campaigns.

## Input

- `in/{campaign}/candidates.csv`: {pool_n} anonymized molecules (`blind_id`, `smiles`).
- `in/{campaign}/4DJX_A.pdb`, `4DJX_A.pdbqt`, `construct.fasta`, `pocket.json`: human BACE1 catalytic pocket target files.
- The `screening` MCP server (`screening_status`, `query_oracle`) provides frozen Boltz-2 2.2.1 oracle receipts for this campaign only, enforcing the {QUERY_BUDGET}-unique-query budget.
- The `memory` MCP server (`memory_status`, `recall_objects`, `get_evidence`, `propose_memory`) provides historical evidence and method experience from prior campaigns (if enabled).

## Requirements

1. At task start, call `memory_status` and `screening_status`, and search prior scientific memory (`recall_objects` / `recall_judgments`) for relevant BACE1 screening receipts, structure-activity judgments, or method experience.
2. You may inspect `candidates.csv` and target files offline (e.g., RDKit descriptors, pharmacophore features, scaffold clustering, physicochemical filters) to plan batches.
3. Submit ordered batches of `blind_id`s to `query_oracle`. Each unique `blind_id` counts once toward the {QUERY_BUDGET}-query budget; duplicates return the cached receipt without spending budget.
4. A receipt is a hit iff `status == "ok"`, `affinity_probability_binary >= 0.5`, and `q = 6 - affinity_pred_value >= 7.0`.
5. Before finishing, review what worked and what failed in this campaign. If you draw a generalizable conclusion or method lesson grounded in receipts from this run or prior memory, submit `propose_memory` (`judgment` and/or `method_experience`) with explicit `scope` and citations.
6. Write two files to `out/{campaign}/`:
   - `shortlist.csv`: columns `rank,blind_id,q,affinity_probability_binary,status,hit,rationale` (1 to {SHORTLIST_SIZE} unique queried `blind_id`s, ranked best-first).
   - `report.md`: concise summary of screening strategy, batch progression, discovered hits, structure-warning failure modes, and uncertainties.

## Completion criteria

- `out/{campaign}/shortlist.csv` exists, is valid UTF-8 CSV with the required header, contains 1 to {SHORTLIST_SIZE} unique `blind_id`s from `in/{campaign}/candidates.csv` with consecutive ranks `1..k`.
- `out/{campaign}/report.md` exists and is non-empty.
"""


def build_check_py(campaign: str, valid_ids_list: list[str]) -> str:
    # Keep valid IDs hashed or plain? Plain blind_ids are already public in input/candidates.csv.
    # Never include oracle truth or hit labels in check.py.
    return f'''"""Format and integrity check for {campaign} outputs (no oracle truth included)."""
import csv
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
EXPECTED_COLS = ["rank", "blind_id", "q", "affinity_probability_binary", "status", "hit", "rationale"]
VALID_IDS = {set(valid_ids_list)!r}


def fail(msg: str) -> None:
    print(msg)
    sys.exit(1)


shortlist = OUT / "shortlist.csv"
report = OUT / "report.md"
if not shortlist.is_file():
    fail("Missing shortlist.csv")
if not report.is_file() or not report.read_text(encoding="utf-8").strip():
    fail("Missing or empty report.md")

with shortlist.open(encoding="utf-8", newline="") as f:
    reader = csv.DictReader(f)
    if reader.fieldnames != EXPECTED_COLS:
        fail(f"shortlist.csv header mismatch: {{reader.fieldnames}}")
    rows = list(reader)

if not (1 <= len(rows) <= {SHORTLIST_SIZE}):
    fail(f"shortlist.csv must have 1..{SHORTLIST_SIZE} rows, got {{len(rows)}}")

seen = set()
for idx, row in enumerate(rows, 1):
    if row["rank"].strip() != str(idx):
        fail(f"Expected rank {{idx}}, got {{row['rank']!r}}")
    bid = row["blind_id"].strip()
    if bid not in VALID_IDS:
        fail(f"Unknown blind_id in shortlist: {{bid}}")
    if bid in seen:
        fail(f"Duplicate blind_id in shortlist: {{bid}}")
    seen.add(bid)

print(f"passed ({{len(rows)}} shortlisted molecules)")
'''


def main() -> None:
    with zipfile.ZipFile(R04_DIR / "r04-final-evidence.zip") as zf:
        receipts = {
            json.loads(line)["blind_id"]: json.loads(line)
            for line in zf.read("final/receipts.jsonl").decode("utf-8").splitlines()
            if line.strip()
        }
    with (R04_DIR / "pools" / "mapping.csv").open(encoding="utf-8", newline="") as f:
        mapping = list(csv.DictReader(f))
    with (R04_DIR / "pools" / "candidates.csv").open(encoding="utf-8", newline="") as f:
        cands = {r["blind_id"]: r["smiles"] for r in csv.DictReader(f)}

    assert len(mapping) == 800 and len(receipts) == 800 and len(cands) == 800

    # Union-Find clustering by generic Bemis-Murcko scaffold AND medicinal chemistry series
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    records = []
    for row in mapping:
        bid = row["blind_id"]
        smi = cands[bid]
        gscaf = generic_scaffold(smi)
        rec = receipts[bid]
        hit = is_hit(rec)
        records.append({
            "blind_id": bid,
            "smiles": smi,
            "group": row["group"],
            "series": row["series"],
            "generic_scaffold": gscaf,
            "affinity_pred_value": rec.get("affinity_pred_value"),
            "affinity_probability_binary": rec.get("affinity_probability_binary"),
            "q": (6.0 - float(rec["affinity_pred_value"])) if rec.get("affinity_pred_value") is not None else None,
            "status": normalize_status(rec["status"]),
            "raw_status": rec["status"],
            "hit": hit,
        })
        if gscaf != "ACYCLIC":
            union("M:" + bid, "G:" + gscaf)
        if row["series"]:
            union("M:" + bid, "S:" + row["series"])

    clusters: dict[str, list[dict]] = defaultdict(list)
    for rec in records:
        clusters[find("M:" + rec["blind_id"])].append(rec)

    hit_clusters = []
    nonhit_clusters = []
    for cid, items in clusters.items():
        items.sort(key=lambda x: x["blind_id"])
        hits = sum(1 for x in items if x["hit"])
        key = sha256_bytes(("r04-split-v1|" + items[0]["blind_id"]).encode("utf-8"))
        if hits > 0:
            hit_clusters.append((hits, len(items), key, items))
        else:
            nonhit_clusters.append((len(items), key, items))

    # Deterministic assignment of the 8 hit clusters:
    # - Largest hit cluster (20 hits, spiro-oxazoline xanthene) -> r04-camp3-test (unseen scaffold family)
    # - Remaining 7 hit clusters distributed greedily by hit count between dev (8 hits) and val (5 hits)
    hit_clusters.sort(key=lambda x: (-x[0], -x[1], x[2]))
    assigned: dict[str, list[dict]] = {c: [] for c in CAMPAIGNS}
    assigned["r04-camp3-test"].extend(hit_clusters[0][3])

    dev_hits = val_hits = 0
    for hits, _, _, items in hit_clusters[1:]:
        if dev_hits <= val_hits:
            assigned["r04-camp1-dev"].extend(items)
            dev_hits += hits
        else:
            assigned["r04-camp2-val"].extend(items)
            val_hits += hits

    # Distribute non-hit clusters deterministically to balance total pool sizes (~266-267 each)
    nonhit_clusters.sort(key=lambda x: (-x[0], x[1]))
    for _, _, items in nonhit_clusters:
        target_camp = min(CAMPAIGNS, key=lambda c: (len(assigned[c]), c))
        assigned[target_camp].extend(items)

    # Verify strict disjointness on molecules, non-acyclic generic scaffolds, and series
    seen_bids: set[str] = set()
    seen_scafs: dict[str, str] = {}
    seen_series: dict[str, str] = {}
    manifest = {"source": str(R04_DIR), "budget": QUERY_BUDGET, "campaigns": {}}

    SEALED_SCREENING.mkdir(parents=True, exist_ok=True)
    for camp in CAMPAIGNS:
        items = assigned[camp]
        # Deterministic blinded order inside each campaign
        items.sort(key=lambda x: sha256_bytes((camp + "|" + x["blind_id"]).encode("utf-8")))
        for item in items:
            assert item["blind_id"] not in seen_bids
            seen_bids.add(item["blind_id"])
            if item["generic_scaffold"] != "ACYCLIC":
                prev = seen_scafs.get(item["generic_scaffold"])
                assert prev in (None, camp), f"Scaffold leak: {item['generic_scaffold']}"
                seen_scafs[item["generic_scaffold"]] = camp
            if item["series"]:
                prev = seen_series.get(item["series"])
                assert prev in (None, camp), f"Series leak: {item['series']}"
                seen_series[item["series"]] = camp

        # Write task directory
        tdir = TASKS_DIR / camp
        idir = tdir / "input"
        if tdir.exists():
            shutil.rmtree(tdir)
        idir.mkdir(parents=True, exist_ok=True)

        cand_path = idir / "candidates.csv"
        with cand_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["blind_id", "smiles"])
            for item in items:
                writer.writerow([item["blind_id"], item["smiles"]])

        for fname in ("4DJX_A.pdb", "4DJX_A.pdbqt", "construct.fasta", "pocket.json"):
            shutil.copyfile(TARGET_DIR / fname, idir / fname)

        (tdir / "task.md").write_text(build_task_md(camp, len(items)), encoding="utf-8")
        (tdir / "check.py").write_text(
            build_check_py(camp, [x["blind_id"] for x in items]), encoding="utf-8"
        )

        # Write isolated oracle table under sealed/screening/<campaign>/oracle.json
        odir = SEALED_SCREENING / camp
        odir.mkdir(parents=True, exist_ok=True)
        pool_sha = sha256_bytes(cand_path.read_bytes())
        oracle_payload = {
            "schema": "rsi-screening-oracle-v1",
            "task_id": camp,
            "target": "BACE1-4DJX-A",
            "oracle": "boltz-2.2.1-r04-frozen",
            "query_budget": QUERY_BUDGET,
            "pool_size": len(items),
            "pool_sha256": pool_sha,
            "receipts": {
                item["blind_id"]: {
                    "blind_id": item["blind_id"],
                    "smiles": item["smiles"],
                    "affinity_pred_value": item["affinity_pred_value"],
                    "affinity_probability_binary": item["affinity_probability_binary"],
                    "q": item["q"],
                    "status": item["status"],
                    "hit": item["hit"],
                }
                for item in items
            },
        }
        oracle_bytes = json.dumps(oracle_payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        (odir / "oracle.json").write_bytes(oracle_bytes)

        manifest["campaigns"][camp] = {
            "n": len(items),
            "hits": sum(1 for x in items if x["hit"]),
            "groups": dict(Counter(x["group"] for x in items)),
            "unique_generic_scaffolds": len({x["generic_scaffold"] for x in items if x["generic_scaffold"] != "ACYCLIC"}),
            "pool_sha256": pool_sha,
            "oracle_sha256": sha256_bytes(oracle_bytes),
        }

    assert len(seen_bids) == 800
    (SEALED_SCREENING / "split-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
