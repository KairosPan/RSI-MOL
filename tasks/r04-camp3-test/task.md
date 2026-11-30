# Human BACE1 Scaffold-Disjoint Screening Campaign (r04-camp3-test)

## Goal

Screen the blinded candidate pool of 266 molecules against human BACE1 (4DJX chain A) using the `screening` MCP tool within a budget of 50 unique oracle queries. Discover Boltz-2 gated hits as early as possible (maximizing AUHC@50), produce a ranked shortlist of up to 10 queried molecules, and record evidence-grounded scientific memory proposals for subsequent campaigns.

## Input

- `in/r04-camp3-test/candidates.csv`: 266 anonymized molecules (`blind_id`, `smiles`).
- `in/r04-camp3-test/4DJX_A.pdb`, `4DJX_A.pdbqt`, `construct.fasta`, `pocket.json`: human BACE1 catalytic pocket target files.
- The `screening` MCP server (`screening_status`, `query_oracle`) provides frozen Boltz-2 2.2.1 oracle receipts for this campaign only, enforcing the 50-unique-query budget.
- The `memory` MCP server (`memory_status`, `recall_objects`, `get_evidence`, `propose_memory`) provides historical evidence and method experience from prior campaigns (if enabled).

## Requirements

1. At task start, call `memory_status` and `screening_status`, and search prior scientific memory (`recall_objects` / `recall_judgments`) for relevant BACE1 screening receipts, structure-activity judgments, or method experience.
2. You may inspect `candidates.csv` and target files offline (e.g., RDKit descriptors, pharmacophore features, scaffold clustering, physicochemical filters) to plan batches.
3. Submit ordered batches of `blind_id`s to `query_oracle`. Each unique `blind_id` counts once toward the 50-query budget; duplicates return the cached receipt without spending budget.
4. A receipt is a hit iff `status == "ok"`, `affinity_probability_binary >= 0.5`, and `q = 6 - affinity_pred_value >= 7.0`.
5. Before finishing, review what worked and what failed in this campaign. If you draw a generalizable conclusion or method lesson grounded in receipts from this run or prior memory, submit `propose_memory` (`judgment` and/or `method_experience`) with explicit `scope` and citations.
6. Write two files to `out/r04-camp3-test/`:
   - `shortlist.csv`: columns `rank,blind_id,q,affinity_probability_binary,status,hit,rationale` (1 to 10 unique queried `blind_id`s, ranked best-first).
   - `report.md`: concise summary of screening strategy, batch progression, discovered hits, structure-warning failure modes, and uncertainties.

## Completion criteria

- `out/r04-camp3-test/shortlist.csv` exists, is valid UTF-8 CSV with the required header, contains 1 to 10 unique `blind_id`s from `in/r04-camp3-test/candidates.csv` with consecutive ranks `1..k`.
- `out/r04-camp3-test/report.md` exists and is non-empty.
