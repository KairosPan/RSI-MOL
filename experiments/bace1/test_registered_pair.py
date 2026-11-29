"""CPU-only owner admission and public staging using entirely synthetic rounds."""

import csv
from contextlib import closing, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import evaluation as ev
import runner


def save(path, value):
    raw = ev.encode(value).encode()
    path.write_bytes(raw)
    return ev.sha(raw)


def table(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return ev.sha(path.read_bytes())


def full_b200_fixture():
    software = ev.document(ev.run_judge_b200.LOCK_FILE.read_bytes())
    return dict(gpu="NVIDIA B200", gpu_family="B200", gpu_memory_bytes=180000*1024**2,
                nvidia_smi_memory_mib=180000, compute_capability=[10, 0], sm_count=148,
                mig_mode="Disabled", mig_profile=None, slurm_partition="dgx-b200", system="Linux",
                architecture=software["architecture"], libc=["glibc", "2.35"], driver="fixture",
                versions=software["packages"], python=software["python"], torch_cuda=software["torch_cuda"],
                torch_build=software["torch_build"])


def stage(root, name, ids, registered, environment, pilot_links=None, hits=5):
    folder = root / name
    folder.mkdir()
    roster = ("\n".join(ids) + "\n").encode()
    (folder / "roster.txt").write_bytes(roster)
    manifest = dict(stage=name, scope="P2 BACE1 4DJX A Boltz-2 rank-0",
                    pool_sha256=registered.receipt[name + "_sha256"], roster_sha256=ev.sha(roster),
                    configuration=registered.configuration, environment=environment, **(pilot_links or {}))
    manifest_sha = save(folder / "manifest.json", manifest)
    lines = []
    for index, ident in enumerate(ids, 1):
        attempt = folder / f"{index:03d}" / "launch-0001"
        qc = attempt / "qc"
        qc.mkdir(parents=True)
        affinity = dict(affinity_pred_value=-1 if index <= hits else 0, affinity_probability_binary=0.5)
        receipt = dict(blind_id=ident, status="正常", **affinity)
        lines.append(ev.encode(receipt))
        save(attempt.parent / "final.json", receipt)
        save(attempt / "completed.json", dict(receipt=receipt))
        save(qc / "receipt.json", receipt)
        spec = {"sequences": [{"ligand": {"id": "L", "smiles": "CC"}}]}
        digests = {"candidate.yaml": save(attempt / "candidate.yaml", spec),
                   "affinity_candidate.json": save(attempt / "affinity_candidate.json", affinity)}
        (attempt / "candidate_model_0.cif").write_bytes(b"fixture")
        digests["candidate_model_0.cif"] = ev.sha(b"fixture")
        save(qc / "audit.json", dict(source_sha256=digests, min_protein_ligand_vdw_ratio=0.75,
             asp93_asp289_dyad_min_angstrom=4.5, stereochemistry_preserved=True,
             posebusters=dict.fromkeys(("Sanitization", "Bond lengths", "Internal steric clash"), True)))
    raw = ("\n".join(lines) + "\n").encode()
    (folder / "receipts.jsonl").write_bytes(raw)
    save(folder / "completion.json", dict(complete_n=len(ids), manifest_sha256=manifest_sha, receipts_sha256=ev.sha(raw)))
    if name == "pilot":
        if ev.run_judge_r02.measure_only(registered.receipt):
            summary = ev.run_judge_r02.measure_pilot(ids, lines)
            return dict(pilot_manifest_sha256=manifest_sha, pilot_receipts_sha256=ev.sha(raw),
                        pilot_summary_sha256=save(folder / "pilot_summary.json", summary),
                        admission="completion_only", p0=summary["p0"], initial_arms=["rsi"],
                        pilot_plan_sha256=registered.receipt["pilot_plan_sha256"])
        return dict(pilot_manifest_sha256=manifest_sha, pilot_receipts_sha256=ev.sha(raw),
                    pilot_gate_sha256=save(folder / "pilot_gate.json", ev.check_pilot(ids, lines)))


class RegisteredPairTests(unittest.TestCase):
    def test_committed_first_lab_stop_needs_no_second_model_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"rsi").mkdir()
            first = ({"action":"stop","report":"no query requested"}, root/"original-strategy", {})
            with patch.object(runner, "round_call") as model, patch.object(ev, "finish") as finish, \
                    patch.object(ev, "submit") as submit:
                runner.run_arm("rsi", root, root/"db", ev.R02_PHASE1_SEED, {}, None, first=first)
            model.assert_not_called()
            submit.assert_not_called()
            finish.assert_called_once_with(root/"db", "rsi", "voluntary-stop")

    def test_new_round_cannot_use_a_historical_stage_or_unregistered_public_material(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pids, fids = ([f"{prefix}{i:03d}" for i in range(count)] for prefix, count in (("P", 100), ("B", 500)))
            pool = ["blind_id", "canonical_smiles", "inchikey"]
            pilot_sha = table(root / "pilot.csv", pool, ((i, "CC", i) for i in pids))
            formal_sha = table(root / "formal.csv", pool, ((i, "CC", i) for i in fids))
            public = root / "candidates.csv"
            public_sha = table(public, ["blind_id", "smiles"], ((i, "CC") for i in reversed(fids)))
            mapping = table(root / "mapping.csv", ["blind_id", "inchikey", "source_record", "reference_key", "maximum_tanimoto"],
                            ((i, i, "fixture", "fixture", 0.25) for i in fids))
            protocol = ev.sha((runner.HERE / "protocol-stratified-r02.md").read_bytes())
            manifest_sha = save(root / "pools.json", dict(run_id="fixture-b200-r02", preregistration_sha256=protocol,
                public_sha256=public_sha, formal_sha256=formal_sha,
                pilot_csv_sha256=pilot_sha, references_sha256=ev.FROZEN["evaluator/source/bace1_reference_freeze.csv"],
                pilot_n=100, formal_n=500, formal_unique_full_inchikeys=500, pilot_overlap_full_inchikey=0,
                mapping_sha256=mapping, reference_max_observed=0.25, excluded_legacy_n=600, excluded_calibration_n=13,
                selected_legacy_overlap=0, selected_calibration_overlap=0))
            receipt = dict(schema="bace1-round-registration-v1", round="r02", run_id="fixture-b200-r02",
                           partition="dgx-b200", pilot_sha256=pilot_sha, formal_sha256=formal_sha,
                           public_sha256=public_sha, pool_manifest_sha256=manifest_sha, preregistration_sha256=protocol)
            reg = root / "registration.json"
            digest = save(reg, receipt)
            with self.assertRaises(ValueError):
                ev.read_registration(reg, "0" * 64)
            registered = ev.read_registration(reg, digest)
            lock = ev.run_judge_b200.LOCK_FILE
            env = full_b200_fixture()
            links = stage(root, "pilot", pids, registered, env)
            stage(root, "formal", fids, registered, env, links)
            args = SimpleNamespace(lock=lock, registration=reg, registration_sha256=digest,
                                   pilot_pool=root / "pilot.csv", formal_pool=root / "formal.csv",
                                   pilot_results=root / "pilot", formal_results=root / "formal", candidates=public,
                                   pool_manifest=root / "pools.json", db=root / "pair.db", phase=1, seed=ev.R02_PHASE1_SEED)
            config = ev.initialize(args)["config"]
            with self.assertRaisesRegex(ValueError, "preregistered phase and seed"):
                ev.validate_pair_seed(1, "arbitrary owner text", config)
            self.assertEqual(config["p0"], 0.05)
            self.assertEqual(ev.admitted_pair_environment(config, registered), env)
            for changed in (dict(public_csv_sha256="other"), dict(judge_run_id="wrong"),
                            dict(judge_environment={**env, "mig_mode": "Enabled"})):
                with self.subTest(changed=tuple(changed)), self.assertRaises(ValueError):
                    ev.admitted_pair_environment({**config, **changed}, registered)
            with self.assertRaisesRegex(ValueError, "external registration"):
                ev.admitted_pair_environment(config)
            with self.assertRaisesRegex(ValueError, "external round registration"):
                ev.read_stage("pilot", args.pilot_pool, args.pilot_results, lock.read_bytes())
            measured = dict(receipt, initial_arms=["rsi"], pilot_policy="measure_only",
                          arm_plan_sha256=ev.sha((runner.HERE/"r02-rsi-arm.md").read_bytes()),
                          pilot_plan_sha256=ev.sha((runner.HERE/"r02-pilot-baseline.md").read_bytes()))
            measured_path = root / "measurement.json"
            with self.assertRaises(ValueError):
                ev.read_registration(measured_path, save(measured_path, {**measured, "pilot_policy":"skip"}))
            measured_hash = save(measured_path, measured)
            measured_reg = ev.read_registration(measured_path, measured_hash)
            for h in (0,16):
                case = root / f"hits-{h}"
                case.mkdir()
                measured_links = stage(case, "pilot", pids, measured_reg, env, hits=h)
                stage(case, "formal", fids, measured_reg, env, measured_links)
                measured_args = SimpleNamespace(**{**vars(args), "registration":measured_path, "registration_sha256":measured_hash,
                                              "pilot_results":case/"pilot", "formal_results":case/"formal", "db":case/"test.db"})
                cfg = ev.initialize(measured_args)["config"]
                self.assertEqual(ev.admitted_pair_environment(cfg, measured_reg), env)
                self.assertEqual((cfg["p0"],cfg["pilot_hits"],cfg["pilot_n"]), (h/100,h,100))
                for k in ("pilot_manifest_sha256","pilot_summary_sha256","pilot_receipts_sha256"):
                    self.assertEqual(cfg[k],measured_links[k])
                ev.submit(measured_args.db, "rsi", dict(batch_id="example", ids=fids[:1]))
                trace = ev.trace(measured_args.db,"rsi")
                summary = ev.report(measured_args.db)["arms"]["rsi"]
                expected_ef = 100/h if h else None
                for stats in (summary,trace["summary"]):
                    self.assertEqual((stats["p0"],stats["hit_rate"],stats["EF"]), (h/100,1.0,expected_ef))
                self.assertEqual(trace["curve"][0]["EF"], expected_ef)
                fm_path = case/"formal/manifest.json"
                fm = ev.document(fm_path.read_bytes())
                seal_path = case/"formal/completion.json"
                seal = ev.document(seal_path.read_bytes())
                save(seal_path, {**seal,"manifest_sha256":save(fm_path,{**fm,"p0":0.52})})
                with self.assertRaisesRegex(ValueError,"does not cite"):
                    ev.read_inputs(measured_args)
                save(case/"pilot/pilot_summary.json", {"H":h+1})
                with self.assertRaisesRegex(ValueError,"summary differs"):
                    ev.read_inputs(measured_args)
                pilot_seal = case/"pilot/completion.json"
                save(pilot_seal, {**ev.document(pilot_seal.read_bytes()),"complete_n":99})
                with self.assertRaisesRegex(ValueError,"incomplete"):
                    ev.read_inputs(measured_args)
            with self.assertRaisesRegex(ValueError, "require --pilot"):
                ev.read_inputs(SimpleNamespace(**{**vars(args),"pilot_pool":None,"pilot_results":None}))
            (root / "private-guide.md").write_text("evaluator notes", encoding="utf-8")
            public_files = runner.read_public(public, registered)
            self.assertEqual(set(public_files), {"task.md", "candidates.csv", *runner.TARGETS})
            self.assertEqual(public_files["candidates.csv"], public.read_bytes())
            with self.assertRaises(runner.Refused):
                runner.read_public(root / "private-guide.md", registered)
            extra_hash = table(public, ["blind_id", "smiles", "label"], ((i, "CC", 1) for i in fids))
            extra = ev.read_registration(reg, save(reg, {**receipt, "public_sha256": extra_hash}))
            with self.assertRaisesRegex(ValueError, "CSV columns"):
                runner.read_public(public, extra)

    @unittest.skipUnless(os.name == "nt", "Windows owner runner")
    def test_rsi_only_dispatch_uses_its_history_and_never_dispatches_static(self):
        if not (sys.flags.isolated and sys.flags.dont_write_bytecode):
            command = [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", str(runner.HERE),
                       "-p", Path(__file__).name, "-k", self._testMethodName]
            check = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
            return
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            public = root / "candidates.csv"
            ids = [f"B{i:03d}" for i in range(500)]
            public_sha = table(public, ["blind_id", "smiles"], ((i, "CC") for i in ids))
            receipt = dict(schema="bace1-round-registration-v1", round="r02", run_id="fixture-solo-r02",
                           partition="dgx-b200", pilot_sha256="1"*64, formal_sha256="2"*64, public_sha256=public_sha,
                           pool_manifest_sha256="3"*64, initial_arms=["rsi"],
                           preregistration_sha256=ev.sha((runner.HERE / "protocol-stratified-r02.md").read_bytes()),
                           arm_plan_sha256=ev.sha((runner.HERE / "r02-rsi-arm.md").read_bytes()))
            reg = root / "round.json"
            digest = save(reg, receipt)
            registered = ev.read_registration(reg, digest)
            truth = {i:ev.encode(dict(blind_id=i, status="正常", affinity_probability_binary=0.9,
                                      affinity_pred_value=-1.0)) for i in ids}
            config = dict(p0=0.05, public_csv_sha256=public_sha, lock_sha256=ev.sha(ev.run_judge_b200.LOCK_FILE.read_bytes()),
                          judge_environment=full_b200_fixture(), judge_run_id=receipt["run_id"],
                          judge_partition=receipt["partition"], pool_manifest_sha256=receipt["pool_manifest_sha256"],
                          pilot_pool_sha256=receipt["pilot_sha256"], formal_pool_sha256=receipt["formal_sha256"],
                          judge_configuration_sha256=ev.sha(ev.encode(registered.configuration).encode()),
                          round_registration_sha256=digest, pilot_receipts_sha256="4"*64, formal_receipts_sha256="5"*64,
                          initial_arms=["rsi"], arm_plan_sha256=receipt["arm_plan_sha256"])
            args = SimpleNamespace(db=root/"db", command="arm", arm="rsi", candidates=public, endpoint="http://127.0.0.1:1/v1",
                                   registration=reg, registration_sha256=registered.sha256, call_seconds=30, phase=1,
                                   seed=ev.R02_PHASE1_SEED)
            with patch.object(ev, "read_inputs", return_value=(config,truth)):
                ev.initialize(args)
            roles = []

            def profile(base, home, work, published, strategy, role, protected):
                self.assertEqual(protected["opposite_arm"].name, "unavailable-arm")
                self.assertTrue(protected["opposite_arm"].is_dir())
                self.assertFalse((work.parent.parent.parent / "static").exists())
                self.assertIsNotNone(strategy)
                return {"fixture": True}

            def model(**call):
                folder = call["cwd"].parent
                role = folder.name.split("-")[1]
                roles.append(role)
                history = ev.document((folder / "public/receipts.json").read_bytes())
                self.assertEqual(history, [] if len(roles) == 1 else [ev.document(truth[ids[0]])])
                self.assertEqual(set(p.name for p in (folder/"public").iterdir()),
                                 {"candidates.csv","receipts.json","task.md",*runner.TARGETS})
                strategy = folder / "strategy"
                if len(roles) == 1:
                    self.assertTrue((strategy/"AGENTS.md").is_file())
                    reply = ev.encode({"action":"query","ids":[ids[0]]})
                elif role == "meta":
                    (strategy/"memo.txt").write_text("feedback reviewed")
                    reply = "updated"
                else:
                    self.assertEqual((strategy/"memo.txt").read_text(), "feedback reviewed")
                    reply = ev.encode({"action":"stop","report":"completed"})
                return SimpleNamespace(status="finished",cpu_seconds=0.01,usage={"input_tokens":9},last_message=reply)

            with patch.object(runner, "SEALED", root), patch.object(runner.sandbox, "check_profile", side_effect=profile), \
                    patch.object(runner, "run_codex", side_effect=model):
                with self.assertRaisesRegex(runner.Refused, "external registration"):
                    runner.run_pair(args)
                self.assertFalse((root/"runs").exists())
                with redirect_stdout(io.StringIO()) as output:
                    runner.run_registered(args, single=True)
                summary = ev.document(output.getvalue())
                self.assertEqual(roles, ["lab", "meta", "lab"])
                self.assertEqual([r["role"] for r in summary["resources"]["calls"]], roles)
                self.assertEqual((summary["arm"],summary["summary"]["T"],summary["summary"]["H"]), ("rsi",1,1))
                self.assertNotIn("delta_AUHC100", summary)
                with self.assertRaisesRegex(runner.Refused, "unused"):
                    runner.run_registered(args, single=True)
            with closing(ev.connect(args.db)) as conn:
                self.assertEqual(ev.history(conn, "static", truth)[:2], ("unknown",0))
            self.assertEqual(set(ev.report(args.db)["arms"]), {"rsi"})
            for func, params in ((ev.submit, ("static",dict(batch_id="x",ids=[ids[0]]))),
                                 (ev.finish, ("static","voluntary-stop")), (ev.trace, ("static",))):
                with self.assertRaisesRegex(ValueError, "registered selection"):
                    func(args.db, *params)
            with self.assertRaisesRegex(ValueError, "single-arm"):
                ev.paired([args.db])

            # Replay the committed Lab request after measuring a zero-hit pilot.
            # The separate bootstrap module tests its cryptographic artifact verification.
            measured = dict(receipt, pilot_policy="measure_only",
                            pilot_plan_sha256=ev.sha((runner.HERE/"r02-pilot-baseline.md").read_bytes()))
            measured_hash = save(reg, measured)
            measured_reg = ev.read_registration(reg, measured_hash)
            measured_config = dict(config, p0=0.0, pilot_hits=0, pilot_n=100,
                                    admission="completion_only", pilot_policy="measure_only",
                                    pilot_plan_sha256=measured["pilot_plan_sha256"],
                                    pilot_summary_sha256="6"*64, pilot_manifest_sha256="7"*64,
                                    judge_configuration_sha256=ev.sha(ev.encode(measured_reg.configuration).encode()),
                                    round_registration_sha256=measured_hash)
            args.db, args.registration_sha256 = root/"measured.db", measured_hash
            with patch.object(ev, "read_inputs", return_value=(measured_config, truth)):
                ev.initialize(args)
            prior = root / "precommitted-strategy"
            prior.mkdir()
            (prior / "first-idea").write_text("first Lab strategy")
            args.first_batch = root / "first.json"
            decision = {"action":"query","ids":[ids[0]]}
            args.first_batch_sha256 = save(args.first_batch, decision)
            loader = ModuleType("rsi_first_batch")
            def load_checkpoint(path, expected, *, registered, seed, inputs, baseline_info):
                self.assertEqual(ev.sha(path.read_bytes()), expected)
                self.assertEqual(registered.sha256, measured_hash)
                self.assertEqual(seed, ev.R02_PHASE1_SEED)
                self.assertEqual(baseline_info["version"], "V0001")
                return decision, prior, {"role":"lab","status":"finished","usage":{"input_tokens":7}}
            loader.load_checkpoint = load_checkpoint
            continuation_roles = []
            def next_model(**call):
                folder = call["cwd"].parent
                self.assertEqual(ev.document((folder/"public/receipts.json").read_bytes()), [ev.document(truth[ids[0]])])
                self.assertEqual((folder/"strategy/first-idea").read_text(), "first Lab strategy")
                role = folder.name.split("-")[1]
                continuation_roles.append(role)
                self.assertTrue(folder.name.startswith("00002-"))
                reply = "reviewed" if role == "meta" else ev.encode({"action":"stop","report":"done"})
                return SimpleNamespace(status="finished",cpu_seconds=.01,usage={"input_tokens":9},last_message=reply)
            with patch.dict(sys.modules, {"rsi_first_batch":loader}), patch.object(runner,"SEALED",root), \
                    patch.object(runner.sandbox,"check_profile",side_effect=profile), \
                    patch.object(runner,"run_codex",side_effect=next_model), redirect_stdout(io.StringIO()) as output:
                runner.run_registered(args, single=True)
            self.assertEqual(continuation_roles, ["meta","lab"])
            result = ev.document(output.getvalue())
            self.assertEqual([r["role"] for r in result["resources"]["calls"]], ["lab","meta","lab"])
            self.assertEqual(result["resources"]["calls"][0]["usage"]["input_tokens"], 7)
            self.assertEqual(result["summary"]["p0"],0.0)
            self.assertIsNone(result["summary"]["EF"])
            with closing(ev.connect(args.db)) as conn:
                self.assertEqual(ev.history(conn,"rsi",truth)[:2],("voluntary-stop",1))
                self.assertEqual(ev.history(conn,"static",truth)[:2],("unknown",0))
