"""Committed stdlib unittest suite for agent-observability-auto-experiment.

Run from anywhere:
    python3 -m unittest discover -v -s agent-observability/agent-observability-auto-experiment/scripts

Covers:
  1. scripts/stats.py — paired bootstrap, paired case t-test, two-sample t-test, Wilson, noise_floor
  2. scripts/loop_helper.py — all 20 subcommands (happy paths, vetoes, edge cases, failure exits)
  3. references/eval_harness_template.{py,mjs} — split/env/count guards, redaction, full-output
     AUTO_EXP_REGRADE=1, AUTO_EXP_WORKERS=4 deterministic ordering, 3-way `select` split, and
     strict Python <-> Node stdout / result-row / error-row parity.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
SKILL_DIR = SCRIPTS_DIR.parent
REFS_DIR = SKILL_DIR / "references"
HELPER = [sys.executable, str(SCRIPTS_DIR / "loop_helper.py")]


def _load_stats():
    spec = importlib.util.spec_from_file_location("auto_exp_stats_test", SCRIPTS_DIR / "stats.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_helper(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(HELPER + args, capture_output=True, text=True)


class TestStats(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stats = _load_stats()

    def test_paired_bootstrap_identical_and_shifted(self) -> None:
        same = {f"c{i}": 0.5 for i in range(10)}
        b_same = self.stats.paired_bootstrap_delta(same, same)
        self.assertEqual(b_same["delta"], 0.0)
        self.assertEqual(b_same["ci_95"], (0.0, 0.0))
        self.assertEqual(b_same["p_two_sided"], 1.0)
        self.assertEqual(b_same["n_moved"], 0)

        shifted = {f"c{i}": 0.7 for i in range(10)}
        b_shift = self.stats.paired_bootstrap_delta(same, shifted)
        self.assertEqual(b_shift["delta"], 0.2)
        self.assertGreater(b_shift["ci_95"][0], 0.0)
        self.assertEqual(b_shift["n_moved"], 10)
        # Deterministic seed reproduces identically
        self.assertEqual(self.stats.paired_bootstrap_delta(same, shifted), b_shift)
        self.assertIsNone(self.stats.paired_bootstrap_delta({"a": 1.0}, {"a": 1.0}))

    def test_paired_case_test_zero_and_nonzero_variance(self) -> None:
        base = {f"c{i}": 0.5 for i in range(10)}
        unif = {f"c{i}": 0.7 for i in range(10)}
        p0 = self.stats.paired_case_test(base, unif)
        self.assertIsNone(p0["t_case"])
        self.assertEqual(p0["sd_d"], 0.0)
        self.assertEqual(p0["n_moved"], 10)

        varied = {f"c{i}": 0.5 + (0.3 if i % 2 == 0 else 0.1) for i in range(10)}
        p1 = self.stats.paired_case_test(base, varied)
        self.assertIsNotNone(p1["t_case"])
        self.assertGreater(p1["t_case"], 2.0)

    def test_t_two_sample_wilson_and_noise_floor(self) -> None:
        self.assertIsNone(self.stats.t_two_sample(0.7, 0.0, 0.5, 0.0, 3))
        # Floating-point pstdev dust (~1e-17 on identical repeating floats like 1/17) must treat se_diff as 0 (None), not t=6.5e15
        self.assertIsNone(self.stats.t_two_sample(2 / 17, 1.38e-17, 1 / 17, 1.38e-17, 3))
        t_asym = self.stats.t_two_sample(0.7, 0.05, 0.5, 0.05, 6, best_runs=3)
        self.assertIsNotNone(t_asym)
        self.assertGreater(t_asym["t_stat"], 5.0)

        self.assertTrue(self.stats.is_binary({"a": 1, "b": 0.0}))
        self.assertFalse(self.stats.is_binary({"a": 0.5}))
        self.assertFalse(self.stats.is_binary({}))

        w = self.stats.wilson(6, 6)
        self.assertTrue(0.60 <= w[0] <= 0.62 and w[1] == 1.0)
        self.assertEqual(self.stats.noise_floor({"a": 0.5, "b": 0.5, "c": 0.5}), 0.0)
        self.assertGreater(self.stats.noise_floor({"a": 0.0, "b": 1.0, "c": 0.0, "d": 1.0}), 0.0)

        # Sub-millicent cost_usd metrics must not round to 0.0 in ci_95 or noise_floor
        micro_base = {f"c{i}": 0.00008 + 0.000005 * (i % 2) for i in range(10)}
        micro_best = {f"c{i}": 0.00004 + 0.000002 * (i % 2) for i in range(10)}
        b_micro = self.stats.paired_bootstrap_delta(micro_base, micro_best)
        self.assertLess(b_micro["ci_95"][1], 0.0)
        self.assertGreater(self.stats.noise_floor(micro_base), 0.0)

        # IEEE-754 float dust (~1e-16) must snap to 0.0 and count n_moved == 0
        dust_a = {f"c{i}": 0.3 for i in range(6)}
        dust_b = {f"c{i}": 0.1 + 0.2 for i in range(6)}
        b_dust = self.stats.paired_bootstrap_delta(dust_a, dust_b)
        self.assertEqual((b_dust["delta"], b_dust["ci_95"], b_dust["n_moved"]), (0.0, (0.0, 0.0), 0))
        self.assertEqual(self.stats.paired_case_test(dust_a, dust_b)["n_moved"], 0)


class TestLoopHelper(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tdir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wj(self, name: str, obj: dict) -> str:
        p = self.tdir / name
        p.write_text(json.dumps(obj))
        return str(p)

    def test_split_gates_and_three_way(self) -> None:
        # < 10 STOP
        tiny = self.tdir / "tiny.jsonl"
        tiny.write_text("".join(json.dumps({"id": f"i{i}", "input": "x"}) + "\n" for i in range(8)))
        r = _run_helper(["split", "--input", str(tiny), "--val-out", str(self.tdir / "v.jsonl"), "--test-out", str(self.tdir / "t.jsonl")])
        self.assertNotEqual(r.returncode, 0)

        # 10-29 -> all_rows: omitting --all-out must error; passing --all-out alone works (no --val-out/--test-out required)
        small = self.tdir / "small.jsonl"
        small.write_text("".join(json.dumps({"id": f"i{i}", "input": "x"}) + "\n" for i in range(20)))
        r_no_out = _run_helper(["split", "--input", str(small)])
        self.assertNotEqual(r_no_out.returncode, 0)
        r = _run_helper(["split", "--input", str(small), "--all-out", str(self.tdir / "a.jsonl")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["split_mode"], "all_rows")
        self.assertTrue((self.tdir / "a.jsonl").exists())

        # Low --ratio on 2-row strata still guarantees n_val >= 1 per stratum
        pairs_corp = self.tdir / "pairs.jsonl"
        pairs_corp.write_text("".join(json.dumps({"id": f"p{i}", "input": "x", "grp": f"g{i // 2}"}) + "\n" for i in range(30)))
        r_low = _run_helper(["split", "--input", str(pairs_corp), "--stratify-by", "grp", "--ratio", "0.05", "--val-out", str(self.tdir / "lv.jsonl"), "--test-out", str(self.tdir / "lt.jsonl")])
        self.assertEqual(r_low.returncode, 0, r_low.stderr)
        sp_low = json.loads(r_low.stdout)
        self.assertGreater(sp_low["val_case_count"], 0)
        self.assertGreater(sp_low["test_case_count"], 0)

        # 120 -> three-way stratified, AND explicit --ratio 0.7 is honored (not rewritten to 0.5)
        corp = self.tdir / "corp.jsonl"
        corp.write_text("".join(json.dumps({"id": f"c{i}", "input": f"q {i}", "expected_output": "A" if i % 2 == 0 else "B"}) + "\n" for i in range(120)))
        r3_70 = _run_helper([
            "split", "--three-way", "--ratio", "0.7", "--select-ratio", "0.15", "--input", str(corp),
            "--val-out", str(self.tdir / "val70.jsonl"),
            "--select-out", str(self.tdir / "sel70.jsonl"),
            "--test-out", str(self.tdir / "test70.jsonl"),
        ])
        self.assertEqual(r3_70.returncode, 0, r3_70.stderr)
        self.assertEqual(json.loads(r3_70.stdout)["val_case_count"], 84)
        r3 = _run_helper([
            "split", "--three-way", "--input", str(corp),
            "--val-out", str(self.tdir / "val.jsonl"),
            "--select-out", str(self.tdir / "sel.jsonl"),
            "--test-out", str(self.tdir / "test.jsonl"),
        ])
        self.assertEqual(r3.returncode, 0, r3.stderr)
        sp = json.loads(r3.stdout)
        self.assertEqual(sp["split_mode"], "three_way")
        self.assertEqual(sp["val_case_count"] + sp["select_case_count"] + sp["test_case_count"], 120)

        # High-cardinality / unique span_name + nullable metadata must STILL split cleanly
        uniq = self.tdir / "uniq_spans.jsonl"
        uniq.write_text("".join(json.dumps({"id": f"u{i}", "input": f"q {i}", "span_name": f"unique_span_{i}", "metadata": None}) + "\n" for i in range(40)))
        r_u = _run_helper(["split", "--input", str(uniq), "--val-out", str(self.tdir / "uv.jsonl"), "--test-out", str(self.tdir / "ut.jsonl"), "--stratify-by", "missing_key"])
        self.assertEqual(r_u.returncode, 0, r_u.stderr)
        sp_u = json.loads(r_u.stdout)
        self.assertGreater(sp_u["val_case_count"], 0)
        self.assertGreater(sp_u["test_case_count"], 0)
        self.assertEqual(sp_u["val_case_count"] + sp_u["test_case_count"], 40)

        # audit-corpus passes on disjoint splits, fails on overlap AND on duplicate ids within a split
        r_ac = _run_helper(["audit-corpus", "--splits", f"val={self.tdir/'val.jsonl'}", f"select={self.tdir/'sel.jsonl'}", f"test={self.tdir/'test.jsonl'}"])
        self.assertEqual(r_ac.returncode, 0, r_ac.stderr)
        r_ov = _run_helper(["audit-corpus", "--splits", f"val={self.tdir/'val.jsonl'}", f"test={self.tdir/'val.jsonl'}"])
        self.assertNotEqual(r_ov.returncode, 0)
        dup_split = self.tdir / "dup_id.jsonl"
        dup_split.write_text(json.dumps({"id": "same", "input": "a"}) + "\n" + json.dumps({"id": "same", "input": "b"}) + "\n")
        self.assertNotEqual(_run_helper(["audit-corpus", "--splits", f"val={dup_split}"]).returncode, 0)
        empty_split = self.tdir / "empty.jsonl"
        empty_split.write_text("")
        self.assertNotEqual(_run_helper(["audit-corpus", "--splits", f"val={empty_split}"]).returncode, 0)

    def test_calibrate_distribution_memorization_and_verify_mean(self) -> None:
        r = _run_helper(["calibrate", "--val-stdev", "0.02", "--test-stdev", "0.05", "--max-runs", "5", "--judge-flip-rate", "0.01", "--guardrails-json", '{"cost_usd":{"baseline":0.02,"stdev":0.001}}'])
        self.assertEqual(r.returncode, 0, r.stderr)
        cal = json.loads(r.stdout)
        self.assertEqual(cal["runs"], 5)
        self.assertGreaterEqual(cal["min_delta"], 0.063)

        # Non-score targets use relative 2% baseline floor (not hardcoded 0.02 or judge_flip_rate)
        self.assertNotEqual(_run_helper(["calibrate", "--target", "cost_usd", "--val-stdev", "0.0001", "--test-stdev", "0.0001", "--max-runs", "5"]).returncode, 0)
        r_cal_cost = _run_helper(["calibrate", "--target", "cost_usd", "--baseline", "0.01", "--val-stdev", "0.00005", "--test-stdev", "0.00005", "--max-runs", "5", "--judge-flip-rate", "0.10"])
        self.assertEqual(r_cal_cost.returncode, 0, r_cal_cost.stderr)
        cal_cost = json.loads(r_cal_cost.stdout)
        self.assertAlmostEqual(cal_cost["min_delta"], 0.0002, places=6)
        self.assertEqual(cal_cost["runs"], 3)
        r_cal_lat = _run_helper(["calibrate", "--target", "latency_s", "--baseline", "20.0", "--val-stdev", "0.1", "--test-stdev", "0.1", "--max-runs", "5"])
        self.assertEqual(r_cal_lat.returncode, 0, r_cal_lat.stderr)
        self.assertAlmostEqual(json.loads(r_cal_lat.stdout)["min_delta"], 0.4, places=6)

        # Sub-microdollar guardrail floor must not round down to 0.0
        r_cal_micro = _run_helper(["calibrate", "--val-stdev", "0.0", "--test-stdev", "0.0", "--max-runs", "5", "--guardrails-json", '{"cost_usd":{"baseline":0.00002,"stdev":0.0}}'])
        self.assertEqual(r_cal_micro.returncode, 0, r_cal_micro.stderr)
        self.assertAlmostEqual(json.loads(r_cal_micro.stdout)["guardrail_floors"]["cost_usd"], 4e-7, places=10)

        r_dist = _run_helper(["distribution", "--per-case-json", '{"a":0.0,"b":0.0,"c":0.667,"d":1.0,"e":1.0,"f":1.0}'])
        dist = json.loads(r_dist.stdout)
        self.assertEqual((dist["q1"], dist["median"], dist["zero"], dist["perfect"]), (0.0, 0.667, 2, 3))

        val_mem = self.tdir / "val_mem.jsonl"
        val_mem.write_text(json.dumps({"id": "m1", "input": "hello world", "expected_output": "secret target answer phrase here"}) + "\n")
        diff_hit = self.tdir / "hit.patch"
        diff_hit.write_text("+x = 'secret target answer phrase here'\n")
        r_mem = _run_helper(["check-memorization", "--diff-file", str(diff_hit), "--val-cache", str(val_mem)])
        self.assertEqual(json.loads(r_mem.stdout)["verdict"], "needs_review")

        res_jsonl = self.tdir / "res.jsonl"
        res_jsonl.write_text("\n".join([
            json.dumps({"id": "c1", "rep": 0, "score": 0.0}),
            json.dumps({"id": "c2", "rep": 0, "score": 1.0}),
            json.dumps({"id": "c1", "rep": 1, "score": 0.5}),
            json.dumps({"id": "c2", "rep": 1, "score": 1.0}),
        ]) + "\n")
        self.assertEqual(_run_helper(["verify-mean", "--results-jsonl", str(res_jsonl), "--printed-mean", "0.625"]).returncode, 0)
        self.assertNotEqual(_run_helper(["verify-mean", "--results-jsonl", str(res_jsonl), "--printed-mean", "0.700"]).returncode, 0)

    def test_decide_audit_record_stop_check_payloads_and_climbability(self) -> None:
        pcm0 = {f"c{i}": (0.0 if i < 6 else 1.0) for i in range(10)}
        pcm1 = {f"c{i}": (0.0 if i < 2 else 1.0) for i in range(10)}
        base = {"dataset_id": "d1", "mean": 0.4, "stdev": 0.01, "runs": 5, "scored": 10, "excluded": 0, "errored": 0, "errored_cases": 0, "truncated": 0, "latency_p50": 1.25, "latency_p95": 1.8, "per_case_means": pcm0, "usage": {"latency_ms_mean": 100.0, "latency_ms_p95": 150.0, "input_tokens_mean": 40.0, "output_tokens_mean": 10.0, "cost_usd_mean": 0.01}}
        cand = {**base, "mean": 0.8, "latency_p50": 0.95, "latency_p95": 1.4, "per_case_means": pcm1}
        bv = self._wj("bv.json", base)
        cv = self._wj("cv.json", cand)
        bt = self._wj("bt.json", {**base, "dataset_id": "t1"})
        ct_up = self._wj("ct_up.json", {**cand, "dataset_id": "t1"})
        ct_flat = self._wj("ct_flat.json", {**base, "dataset_id": "t1"})

        # Kept + significant with lever_layer (including coupled code_and_prompt support)
        r_keep = _run_helper(["decide", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_up, "--min-delta", "0.02", "--lever-layer", "retrieval"])
        dec = json.loads(r_keep.stdout)
        self.assertEqual((dec["decision"], dec["basis"], dec["n_moved"], dec["lever_layer"]), ("kept", "significant", 4, "retrieval"))
        r_coupled = _run_helper(["decide", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_up, "--min-delta", "0.02", "--lever-layer", "code_and_prompt"])
        self.assertEqual(json.loads(r_coupled.stdout)["lever_layer"], "code_and_prompt")
        self.assertEqual(dec["latency_p50"], 0.95)
        self.assertEqual(dec["latency_p95"], 1.4)
        res_path = self._wj("result.json", dec)

        # Dropping even 1 previously scored case on test (even when paired_vs_full_gap <= min_delta)
        # must fail the mechanism audit (basis:audit_failed), not sneak through as kept.
        pcm_drop1 = {k: v for k, v in pcm0.items() if k != "c0"}  # drop one 0.0 case -> mean rises 0.4 -> 0.4444
        ct_drop1 = self._wj("ct_drop1.json", {**base, "dataset_id": "t1", "mean": 4 / 9, "scored": 9, "errored": 3, "errored_cases": 1, "per_case_means": pcm_drop1})
        r_drop1 = _run_helper(["decide", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_drop1, "--min-delta", "0.10"])
        self.assertEqual(json.loads(r_drop1.stdout)["basis"], "audit_failed")

        # Overfit veto
        r_ov = _run_helper(["decide", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_flat, "--min-delta", "0.02"])
        self.assertEqual(json.loads(r_ov.stdout)["basis"], "overfit")

        # Float-dust delta (~1e-16) must stay flat (discarded/within_noise, delta_sign:zero)
        cv_dust = self._wj("cv_dust.json", {**base, "mean": base["mean"] + 1e-16})
        ct_dust = self._wj("ct_dust.json", {**base, "dataset_id": "t1", "mean": base["mean"] + 1e-16})
        r_dust = _run_helper(["decide", "--best-val", bv, "--cand-val", cv_dust, "--best-test", bt, "--cand-test", ct_dust, "--min-delta", "0.02"])
        dec_dust = json.loads(r_dust.stdout)
        self.assertEqual((dec_dust["decision"], dec_dust["basis"]), ("discarded", "within_noise"))
        dust_path = self._wj("dust_res.json", {**dec_dust, "test": {**dec_dust["test"], "delta": 1e-16}})
        r_bt_dust = _run_helper(["build-tags", "--result", dust_path, "--iteration", "1", "--sha", "a" * 40, "--decision", "discarded", "--time-start-ms", "1000", "--time-end-ms", "2000"])
        self.assertIn("delta_sign:zero", json.loads(r_bt_dust.stdout))

        # void_error_profile compares distinct errored_cases against case_count (not multi-rep attempts):
        # 1 flaky case failing on 3 reps (errored=3, errored_cases=1) on a 10-case split stays <= max(1, 0.05*10),
        # while 2 distinct errored cases (errored_cases=2) voids the iteration.
        ct_flaky1 = self._wj("ct_flaky1.json", {**cand, "dataset_id": "t1", "errored": 3, "errored_cases": 1})
        r_f1 = _run_helper(["decide", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_flaky1, "--min-delta", "0.02"])
        self.assertEqual(json.loads(r_f1.stdout)["decision"], "kept")
        ct_flaky2 = self._wj("ct_flaky2.json", {**cand, "dataset_id": "t1", "errored": 2, "errored_cases": 2})
        r_f2 = _run_helper(["decide", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_flaky2, "--min-delta", "0.02"])
        self.assertEqual(json.loads(r_f2.stdout)["basis"], "void_error_profile")

        # all_rows mode
        r_all = _run_helper(["decide", "--split-mode", "all_rows", "--best-all", bv, "--cand-all", cv, "--min-delta", "0.02"])
        self.assertTrue(json.loads(r_all.stdout)["in_sample_warning"])

        # id-keyed audit (also supports pretty-printed multi-line JSON stdout files)
        r_aud = _run_helper(["audit", "--best", bv, "--candidate", cv, "--best-excluded", "0", "--cand-excluded", "0"])
        self.assertEqual(len(json.loads(r_aud.stdout)["flipped_up"]), 4)
        bv_pretty = self.tdir / "bv_pretty.json"
        bv_pretty.write_text(json.dumps(base, indent=2))
        r_aud_p = _run_helper(["audit", "--best", str(bv_pretty), "--candidate", cv])
        self.assertEqual(r_aud_p.returncode, 0, r_aud_p.stderr)
        self.assertEqual(len(json.loads(r_aud_p.stdout)["flipped_up"]), 4)

        # submit-payload carries lever_layer tag and no leading '+'
        r_sp = _run_helper(["submit-payload", "--experiment-id", "exp-1", "--result", res_path, "--iteration", "1", "--sha", "a" * 40, "--decision", "kept", "--reasoning", "KEPT sig", "--time-start-ms", "1000", "--time-end-ms", "2000"])
        tags = json.loads(r_sp.stdout)["metrics"][0]["tags"]
        self.assertFalse(any(":+" in t for t in tags))
        self.assertIn("split:test", tags)
        self.assertIn("lever_layer:retrieval", tags)

        # submit-payload in three_way baseline without explicit headline_split uses select (not test)
        base3_path = self._wj("base3.json", {"basis": "baseline", "val": {"after": 0.5}, "select": {"after": 0.55}})
        r_sp3 = _run_helper(["submit-payload", "--experiment-id", "exp-1", "--result", base3_path, "--split-mode", "three_way", "--iteration", "0", "--sha", "0" * 40, "--decision", "baseline", "--reasoning", "baseline", "--time-start-ms", "1000", "--time-end-ms", "2000"])
        self.assertEqual(r_sp3.returncode, 0, r_sp3.stderr)
        sp3 = json.loads(r_sp3.stdout)["metrics"][0]
        self.assertEqual(sp3["score_value"], 0.55)
        self.assertIn("split:select", sp3["tags"])
        self.assertIn("select_score:0.5500", sp3["tags"])

        # summarize-signals contrasts passing vs failing rows and lists failing trace_ids
        sig_jsonl = self.tdir / "sig.jsonl"
        sig_jsonl.write_text("\n".join([
            json.dumps({"id": "p1", "rep": 0, "score": 1.0, "trace_id": "t_ok", "span_id": "s_ok", "signals": {"retrieved_count": 5, "tools_called": ["search"], "branch": "fast"}}),
            json.dumps({"id": "f1", "rep": 0, "score": 0.0, "trace_id": "t_bad", "span_id": "s_bad", "signals": {"retrieved_count": 0, "tools_called": [], "branch": "fallback", "apm_trace_id": "apm_99"}}),
        ]) + "\n")
        r_sig = _run_helper(["summarize-signals", "--results-jsonl", str(sig_jsonl)])
        self.assertEqual(r_sig.returncode, 0, r_sig.stderr)
        sig = json.loads(r_sig.stdout)
        self.assertEqual(sig["passing"]["numeric_means"]["retrieved_count"], 5.0)
        self.assertEqual(sig["failing"]["numeric_means"]["retrieved_count"], 0.0)
        self.assertEqual(sig["failing_traces_to_inspect"][0]["apm_trace_id"], "apm_99")

        # check-climbability: normal 1-case sampling difference between val and test with small
        # run-to-run stdev (0.002) must still agree via case-level SE (not false-fail on run SE)
        r_cc = _run_helper(["check-climbability", "--val-stdout", bv, "--test-stdout", bt, "--min-shippable-delta", "0.50"])
        self.assertEqual(json.loads(r_cc.stdout)["preflight"], "GO")
        v_pop = self._wj("v_pop.json", {**base, "mean": 0.60, "stdev": 0.002, "per_case_means": {f"v{i}": (1.0 if i < 18 else 0.0) for i in range(30)}})
        t_pop_ok = self._wj("t_pop_ok.json", {**base, "dataset_id": "t1", "mean": 0.65, "stdev": 0.002, "per_case_means": {f"t{i}": (1.0 if i < 13 else 0.0) for i in range(20)}})
        t_pop_bad = self._wj("t_pop_bad.json", {**base, "dataset_id": "t1", "mean": 0.15, "stdev": 0.002, "per_case_means": {f"t{i}": (1.0 if i < 3 else 0.0) for i in range(20)}})
        cc_ok = json.loads(_run_helper(["check-climbability", "--val-stdout", v_pop, "--test-stdout", t_pop_ok, "--min-shippable-delta", "0.35"]).stdout)
        self.assertTrue(cc_ok["population_check"]["agree"])
        cc_bad = json.loads(_run_helper(["check-climbability", "--val-stdout", v_pop, "--test-stdout", t_pop_bad, "--min-shippable-delta", "0.35"]).stdout)
        self.assertFalse(cc_bad["population_check"]["agree"])
        self.assertTrue(cc_bad["population_check"]["needs_redraw"])

        # Unpaired noise_floor > min_shippable_delta or > reachable_ceiling emits GO with caveat
        # (paired comparisons cancel per-case difficulty), while always_zero/perfect/pop mismatch STOP.
        t_low = self._wj("t_low.json", {**base, "dataset_id": "t1", "mean": 0.1333, "stdev": 0.0, "per_case_means": {f"s{i}": (1.0 if i < 4 else 0.0) for i in range(30)}})
        v_low = self._wj("v_low.json", {**base, "mean": 0.10, "stdev": 0.0, "per_case_means": {f"v{i}": (1.0 if i < 6 else 0.0) for i in range(60)}})
        cc_cav = json.loads(_run_helper(["check-climbability", "--val-stdout", v_low, "--test-stdout", t_low, "--min-shippable-delta", "0.05"]).stdout)
        self.assertTrue(cc_cav["preflight"].startswith("GO with caveat:"), cc_cav)
        cc_ceil_cav = json.loads(_run_helper(["check-climbability", "--val-stdout", v_low, "--test-stdout", t_low, "--min-shippable-delta", "0.05", "--reachable-ceiling", "0.08"]).stdout)
        self.assertTrue(cc_ceil_cav["preflight"].startswith("GO with caveat:"), cc_ceil_cav)
        t_zero = self._wj("t_zero.json", {**base, "dataset_id": "t1", "mean": 0.0, "stdev": 0.0, "per_case_means": {f"s{i}": 0.0 for i in range(10)}})
        cc_zero = json.loads(_run_helper(["check-climbability", "--test-stdout", t_zero, "--min-shippable-delta", "0.05"]).stdout)
        self.assertTrue(cc_zero["preflight"].startswith("STOP:"), cc_zero)

        # Lower-is-better score (e.g. error rate): all-1.0 has full downward headroom (NOT perfect STOP),
        # while all-0.0 is perfect (STOP).
        t_ones = self._wj("t_ones.json", {**base, "dataset_id": "t1", "mean": 1.0, "stdev": 0.0, "per_case_means": {f"s{i}": 1.0 for i in range(10)}})
        cc_low_ones = json.loads(_run_helper(["check-climbability", "--test-stdout", t_ones, "--direction", "lower", "--min-shippable-delta", "0.05"]).stdout)
        self.assertEqual((cc_low_ones["saturation_class"], cc_low_ones["preflight"]), ("always_one", "GO"))
        cc_low_zeros = json.loads(_run_helper(["check-climbability", "--test-stdout", t_zero, "--direction", "lower", "--min-shippable-delta", "0.05"]).stdout)
        self.assertEqual(cc_low_zeros["saturation_class"], "perfect")
        self.assertTrue(cc_low_zeros["preflight"].startswith("STOP:"), cc_low_zeros)

        # record + stop-check (2 prompt discards with code in scope -> require_non_prompt_lever=True!)
        cfg = self.tdir / "config.json"
        cfg.write_text(json.dumps({"max_iterations": 8, "files_to_optimize": ["backend/search.py", "prompts/sys.md"], "split_mode": "val_test", "val_dataset_id": "d1", "test_dataset_id": "t1", "test_case_count": 10, "iteration_results": []}))
        _run_helper(["record", "--config", str(cfg), "--row", json.dumps({"iteration": 0, "decision": "baseline", "basis": "baseline", "sha": "0" * 40, "val": {"after": 0.4}, "test": {"after": 0.4, "scored": 10, "excluded": 0, "errored": 0}, "time_start": "2026-10-01T00:00:00Z", "time_end": "2026-10-01T00:01:00Z"})])
        for i in (1, 2):
            _run_helper(["record", "--config", str(cfg), "--row", json.dumps({"iteration": i, "lever_layer": "prompt", "decision": "discarded", "basis": "overfit", "sha": str(i) * 40, "val": {"after": 0.5}, "test": {"after": 0.4, "delta": 0.0, "scored": 10, "excluded": 0, "errored": 0}})])
        sc2 = json.loads(_run_helper(["stop-check", "--config", str(cfg)]).stdout)
        self.assertTrue(sc2["require_non_prompt_lever"])
        _run_helper(["record", "--config", str(cfg), "--row", json.dumps({"iteration": 3, "lever_layer": "prompt", "decision": "discarded", "basis": "overfit", "sha": "3" * 40, "val": {"after": 0.5}, "test": {"after": 0.4, "delta": 0.0, "scored": 10, "excluded": 0, "errored": 0}})])
        self.assertEqual(json.loads(_run_helper(["stop-check", "--config", str(cfg)]).stdout)["action"], "stall_triage")

        # Continuing stall_triage dispatches (e.g. structural breadth_pass) reset discard_streak;
        # terminal dispatches (variance / out_of_scope) stop immediately.
        cfg_st = self.tdir / "cfg_stall.json"
        cfg_st.write_text(cfg.read_text())
        _run_helper(["record", "--config", str(cfg_st), "--row", json.dumps({"iteration": 4, "decision": "no_change", "basis": "stall_triage", "stall_dispatch": "structural", "sha": "3" * 40})])
        sc_struct = json.loads(_run_helper(["stop-check", "--config", str(cfg_st)]).stdout)
        self.assertEqual((sc_struct["action"], sc_struct["plateau_discard_streak"]), ("continue", 0))

        cfg_var = self.tdir / "cfg_var.json"
        cfg_var.write_text(cfg.read_text())
        _run_helper(["record", "--config", str(cfg_var), "--row", json.dumps({"iteration": 4, "decision": "no_change", "basis": "stall_triage", "stall_dispatch": "variance", "sha": "3" * 40})])
        sc_var = json.loads(_run_helper(["stop-check", "--config", str(cfg_var)]).stdout)
        self.assertEqual((sc_var["action"], sc_var["stop_reason"]), ("stop", "noise floor reached (stall: variance)"))

        # pool-confirm
        b_jsonl = self.tdir / "b_test.jsonl"
        g_jsonl = self.tdir / "g_test.jsonl"
        b_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v}) + "\n" for r in range(3) for k, v in pcm0.items()))
        g_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v}) + "\n" for r in range(3) for k, v in pcm1.items()))
        r_pc = _run_helper(["pool-confirm", "--baseline-results", str(b_jsonl), "--best-results", str(g_jsonl), "--min-delta", "0.02", "--dataset-id", "t1"])
        pc = json.loads(r_pc.stdout)
        self.assertEqual(pc["merge_recommendation"], "merge")

        # case-payloads + render-narrative + verify-final
        r_cp = _run_helper(["case-payloads", "--experiment-id", "exp-1", "--results-jsonl", str(g_jsonl), "--iteration", "1", "--split", "test", "--sha", "a" * 40])
        self.assertEqual(json.loads(r_cp.stdout)["total_cases"], 10)
        self.assertEqual(_run_helper(["render-narrative", "--config", str(cfg), "--out", str(self.tdir / "narrative.md")]).returncode, 0)

        # render-narrative in three_way mode renders `select` column & values (not em dashes)
        cfg3 = self.tdir / "cfg3.json"
        cfg3.write_text(json.dumps({
            "split_mode": "three_way",
            "iteration_results": [
                {"iteration": 0, "decision": "baseline", "basis": "baseline", "headline_split": "select", "sha": "0" * 40, "val": {"after": 0.5}, "select": {"after": 0.55, "scored": 30, "excluded": 0, "errored": 0}},
                {"iteration": 1, "lever_layer": "retrieval", "change": "fix query", "decision": "kept", "basis": "significant", "significant": True, "headline_split": "select", "n_moved": 4, "sha": "1" * 40, "val": {"after": 0.7}, "select": {"after": 0.68, "delta": 0.13, "scored": 30, "excluded": 0, "errored": 0}},
            ],
        }))
        narr3 = self.tdir / "narr3.md"
        self.assertEqual(_run_helper(["render-narrative", "--config", str(cfg3), "--out", str(narr3)]).returncode, 0)
        narr3_txt = narr3.read_text()
        self.assertIn("| select | val | Δselect |", narr3_txt)
        self.assertIn("0.6800", narr3_txt)
        self.assertIn("**+0.1300**", narr3_txt)

        # verify-final rejects missing final_result.val in non-all_rows runs
        cfg_data = json.loads(cfg.read_text())
        cfg_data["val_case_count"] = 10
        cfg_data["final_result"] = {
            "merge_recommendation": pc["merge_recommendation"],
            "selection_rounds": 3,
            "noise_calibration": {"runs_final": 5, "min_delta": 0.02},
            "reasoning": "done",
            "test": pc,
        }
        cfg.write_text(json.dumps(cfg_data))
        self.assertNotEqual(_run_helper(["verify-final", "--config", str(cfg)]).returncode, 0)

        cfg_data["final_result"]["val"] = {"dataset_id": "d1", "case_count": 10, "baseline_score": 0.4, "best_score": 0.8, "delta": 0.4}
        cfg.write_text(json.dumps(cfg_data))
        self.assertEqual(_run_helper(["verify-final", "--config", str(cfg)]).returncode, 0)

        # verify-final accepts scored case_count < split_case_count (when rows were excluded/errored)
        # while still rejecting case_count > split_case_count or test.dataset_id == select_dataset_id
        cfg_excl = json.loads(cfg.read_text())
        cfg_excl["test_case_count"] = 12  # 2 rows were excluded; pool-confirm scored 10
        cfg_excl["select_dataset_id"] = "s1"
        cfg.write_text(json.dumps(cfg_excl))
        self.assertEqual(_run_helper(["verify-final", "--config", str(cfg)]).returncode, 0)

        cfg_over = json.loads(cfg.read_text())
        cfg_over["test_case_count"] = 8  # scored 10 > split size 8 -> must fail
        cfg.write_text(json.dumps(cfg_over))
        self.assertNotEqual(_run_helper(["verify-final", "--config", str(cfg)]).returncode, 0)

        cfg_sel_leak = json.loads(cfg.read_text())
        cfg_sel_leak["test_case_count"] = 12
        cfg_sel_leak["test_dataset_id"] = None
        cfg_sel_leak["final_result"]["test"]["dataset_id"] = "s1"
        cfg.write_text(json.dumps(cfg_sel_leak))
        self.assertNotEqual(_run_helper(["verify-final", "--config", str(cfg)]).returncode, 0)

        cfg_bool = json.loads(cfg.read_text())
        cfg_bool["final_result"]["test"]["case_count"] = True
        cfg.write_text(json.dumps(cfg_bool))
        self.assertNotEqual(_run_helper(["verify-final", "--config", str(cfg)]).returncode, 0)

        # verify-final in all_rows mode rejects missing final_result.all and accepts a complete block
        cfg_all = self.tdir / "cfg_all.json"
        cfg_all.write_text(json.dumps({
            "split_mode": "all_rows", "case_count": 15, "val_case_count": 15,
            "final_result": {"merge_recommendation": "merge", "selection_rounds": 2, "noise_calibration": {"runs_final": 3}, "reasoning": "in-sample"},
        }))
        self.assertNotEqual(_run_helper(["verify-final", "--config", str(cfg_all)]).returncode, 0)
        cfg_all_d = json.loads(cfg_all.read_text())
        cfg_all_d["final_result"]["all"] = {"case_count": 15, "baseline_score": 0.5, "best_score": 0.7, "delta": 0.2, "n_moved": 3}
        cfg_all.write_text(json.dumps(cfg_all_d))
        self.assertEqual(_run_helper(["verify-final", "--config", str(cfg_all)]).returncode, 0)

    def test_cost_and_latency_targets_in_decide_and_pool_confirm(self) -> None:
        # Quality stays flat at 0.8, but cost_usd drops from 0.05 to 0.02 across 10 cases
        q_pcm = {f"c{i}": 0.8 for i in range(10)}
        cost_hi = {f"c{i}": 0.05 + (0.002 * (i % 3)) for i in range(10)}
        cost_lo = {f"c{i}": 0.02 + (0.001 * (i % 3)) for i in range(10)}
        lat_hi = {f"c{i}": 2.0 + (0.1 * (i % 3)) for i in range(10)}
        lat_lo = {f"c{i}": 1.0 + (0.05 * (i % 3)) for i in range(10)}

        def mk_std(ds: str, cost_m: dict, lat_m: dict, q_mean: float = 0.8) -> str:
            cm = sum(cost_m.values()) / len(cost_m)
            lm = sum(lat_m.values()) / len(lat_m)
            return self._wj(f"{ds}_{cm:.4f}_{lm:.2f}.json", {
                "dataset_id": ds, "mean": q_mean, "stdev": 0.0, "runs": 3, "scored": 10,
                "excluded": 0, "errored": 0, "errored_cases": 0, "truncated": 0,
                "per_case_means": q_pcm,
                "metric_stats": {
                    "score": {"mean": q_mean, "stdev": 0.0, "run_means": [q_mean] * 3, "per_case_means": q_pcm},
                    "cost_usd": {"mean": cm, "stdev": 0.001, "run_means": [cm] * 3, "per_case_means": cost_m},
                    "latency_s": {"mean": lm, "stdev": 0.02, "run_means": [lm] * 3, "per_case_means": lat_m},
                },
                "usage": {},
            })

        bv = mk_std("v1", cost_hi, lat_hi)
        cv = mk_std("v1", cost_lo, lat_lo)
        bt = mk_std("t1", cost_hi, lat_hi)
        ct = mk_std("t1", cost_lo, lat_lo)

        # Optimizing cost_usd lower keeps a real cost drop even when quality score is flat,
        # AND score_distribution still reflects QUALITY scores (0.8), not cost_usd (0.02)!
        r_cost = _run_helper(["decide", "--target", "cost_usd", "--direction", "lower", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct, "--min-delta", "0.005"])
        self.assertEqual(r_cost.returncode, 0, r_cost.stderr)
        dc = json.loads(r_cost.stdout)
        self.assertEqual((dc["target"], dc["decision"], dc["basis"], dc["n_moved"]), ("cost_usd", "kept", "significant", 10))
        self.assertLess(dc["test"]["delta"], 0.0)
        self.assertEqual(dc["score_distribution"]["median"], 0.8)
        self.assertEqual(dc["quality_scores"]["test"], 0.8)

        # submit-payload for cost_usd target MUST publish quality score (0.8) as score_value,
        # NOT dollars (0.02), and tag objective_cost_usd separately!
        dc_path = self._wj("dc_cost.json", dc)
        r_sp_cost = _run_helper(["submit-payload", "--experiment-id", "exp-1", "--result", dc_path, "--iteration", "1", "--sha", "a" * 40, "--decision", "kept", "--goal-target", "cost_usd", "--goal-direction", "lower", "--reasoning", "cut cost", "--time-start-ms", "1000", "--time-end-ms", "2000"])
        self.assertEqual(r_sp_cost.returncode, 0, r_sp_cost.stderr)
        sp_cost = json.loads(r_sp_cost.stdout)["metrics"][0]
        self.assertEqual(sp_cost["score_value"], 0.8)
        self.assertTrue(any(t.startswith("objective_cost_usd:") for t in sp_cost["tags"]), sp_cost["tags"])
        self.assertIn("test_score:0.8000", sp_cost["tags"])

        # record() on cost_usd target stores quality (0.8) in best_score and cost in best_objective
        cfg_cost = self.tdir / "cfg_cost.json"
        cfg_cost.write_text(json.dumps({"max_iterations": 4, "split_mode": "val_test", "goal": {"target": "cost_usd", "direction": "lower"}, "iteration_results": []}))
        rec_c = json.loads(_run_helper(["record", "--config", str(cfg_cost), "--row", json.dumps({**dc, "iteration": 1, "sha": "a" * 40})]).stdout)
        self.assertEqual(rec_c["best_score"], 0.8)
        self.assertAlmostEqual(rec_c["best_objective"], dc["test"]["after"], places=6)

        # check-climbability --target cost_usd reads cost_usd metric_stats (not quality scores)
        r_cc_cost = _run_helper(["check-climbability", "--target", "cost_usd", "--direction", "lower", "--val-stdout", bv, "--test-stdout", bt, "--min-shippable-delta", "0.01"])
        self.assertEqual(r_cc_cost.returncode, 0, r_cc_cost.stderr)
        ccc = json.loads(r_cc_cost.stdout)
        self.assertEqual((ccc["target"], ccc["saturation_class"], ccc["preflight"]), ("cost_usd", "not_applicable", "GO"))
        self.assertLess(ccc["noise_floor_test"], 0.01)

        # Truncation guard flags increased truncated count even when means improve
        ct_trunc_data = json.loads(Path(ct).read_text())
        ct_trunc_data["truncated"] = 3
        ct_trunc = self._wj("ct_trunc.json", ct_trunc_data)
        r_tr = _run_helper(["decide", "--target", "cost_usd", "--direction", "lower", "--best-val", bv, "--cand-val", cv, "--best-test", bt, "--cand-test", ct_trunc, "--min-delta", "0.005"])
        self.assertTrue(json.loads(r_tr.stdout)["truncation_warnings"])

        # --hold-floors-json computes guardrails automatically inside decide (vetoing quality drop on cost win)
        cv_cheap_badq = mk_std("v1", cost_lo, lat_lo, q_mean=0.4)
        ct_cheap_badq = mk_std("t1", cost_lo, lat_lo, q_mean=0.4)
        r_hold_auto = _run_helper([
            "decide", "--target", "cost_usd", "--direction", "lower",
            "--best-val", bv, "--cand-val", cv_cheap_badq, "--best-test", bt, "--cand-test", ct_cheap_badq,
            "--min-delta", "0.005", "--hold-floors-json", '{"score": 0.02}',
        ])
        self.assertEqual(r_hold_auto.returncode, 0, r_hold_auto.stderr)
        ha = json.loads(r_hold_auto.stdout)
        self.assertEqual((ha["decision"], ha["basis"]), ("discarded", "guardrail_regression"))
        self.assertEqual(ha["guardrails"][0]["status"], "regressed")

        # Quality regression with UNCHANGED cost_usd must NOT be kept as a cost win!
        cv_badq = mk_std("v1", cost_hi, lat_hi, q_mean=0.2)
        ct_badq = mk_std("t1", cost_hi, lat_hi, q_mean=0.2)
        r_badq = _run_helper(["decide", "--target", "cost_usd", "--direction", "lower", "--best-val", bv, "--cand-val", cv_badq, "--best-test", bt, "--cand-test", ct_badq, "--min-delta", "0.005"])
        self.assertEqual(json.loads(r_badq.stdout)["decision"], "discarded")

        # Missing target measurement hard-errors instead of silently falling back to score
        no_cost = self._wj("no_cost.json", {"dataset_id": "t1", "mean": 0.8, "stdev": 0.0, "runs": 3, "scored": 10, "excluded": 0, "errored": 0, "errored_cases": 0, "truncated": 0, "per_case_means": q_pcm, "metric_stats": {"score": {"mean": 0.8, "stdev": 0.0, "run_means": [0.8] * 3, "per_case_means": q_pcm}, "cost_usd": None, "latency_s": None}})
        self.assertNotEqual(_run_helper(["decide", "--target", "cost_usd", "--direction", "lower", "--best-val", bv, "--cand-val", no_cost, "--best-test", bt, "--cand-test", no_cost, "--min-delta", "0.005"]).returncode, 0)

        # pool-confirm on cost_usd lower -> merge; with regressed held quality -> do_not_merge_regression
        b_rows = self.tdir / "cost_base.jsonl"
        g_rows = self.tdir / "cost_good.jsonl"
        badq_rows = self.tdir / "cost_badq.jsonl"
        b_rows.write_text("".join(json.dumps({"id": k, "rep": r, "score": 0.8, "latency_s": lat_hi[k], "usage": {"cost_usd": cost_hi[k]}}) + "\n" for r in range(3) for k in cost_hi))
        g_rows.write_text("".join(json.dumps({"id": k, "rep": r, "score": 0.8, "latency_s": lat_lo[k], "usage": {"cost_usd": cost_lo[k]}}) + "\n" for r in range(3) for k in cost_lo))
        badq_rows.write_text("".join(json.dumps({"id": k, "rep": r, "score": 0.4, "latency_s": lat_lo[k], "usage": {"cost_usd": cost_lo[k]}}) + "\n" for r in range(3) for k in cost_lo))

        r_pc = _run_helper(["pool-confirm", "--target", "cost_usd", "--direction", "lower", "--baseline-results", str(b_rows), "--best-results", str(g_rows), "--min-delta", "0.005", "--hold-score-min-delta", "0.02"])
        self.assertEqual(r_pc.returncode, 0, r_pc.stderr)
        pc = json.loads(r_pc.stdout)
        self.assertEqual((pc["target"], pc["merge_recommendation"]), ("cost_usd", "merge"))
        self.assertLess(pc["delta"], 0.0)

        r_pc_reg = _run_helper(["pool-confirm", "--target", "cost_usd", "--direction", "lower", "--baseline-results", str(b_rows), "--best-results", str(badq_rows), "--min-delta", "0.005", "--hold-score-min-delta", "0.02"])
        self.assertEqual(json.loads(r_pc_reg.stdout)["merge_recommendation"], "do_not_merge_regression")

        # pool-confirm --hold-floors-json enforces cost_usd guardrail on a score target
        score_hi_cost = self.tdir / "score_hi_cost.jsonl"
        score_hi_cost.write_text("".join(json.dumps({"id": k, "rep": r, "score": 1.0, "latency_s": lat_hi[k], "usage": {"cost_usd": cost_hi[k] * 3}}) + "\n" for r in range(3) for k in cost_hi))
        r_pc_cost_guard = _run_helper([
            "pool-confirm", "--target", "score", "--direction", "higher",
            "--baseline-results", str(b_rows), "--best-results", str(score_hi_cost),
            "--min-delta", "0.02", "--hold-floors-json", '{"cost_usd": 0.01}',
        ])
        self.assertEqual(r_pc_cost_guard.returncode, 0, r_pc_cost_guard.stderr)
        pc_cg = json.loads(r_pc_cost_guard.stdout)
        self.assertEqual(pc_cg["merge_recommendation"], "do_not_merge_regression")
        self.assertEqual(pc_cg["guardrails"][0]["status"], "regressed")

        # pool-confirm token pricing includes cache_read_tokens & cache_write_tokens
        cache_b = self.tdir / "cache_base.jsonl"
        cache_g = self.tdir / "cache_good.jsonl"
        cache_b.write_text("".join(json.dumps({"id": f"c{i}", "rep": r, "score": 0.8, "model": "m1", "usage": {"input_tokens": 100, "output_tokens": 50, "cache_write_tokens": 1000, "cache_read_tokens": 0}}) + "\n" for r in range(3) for i in range(10)))
        cache_g.write_text("".join(json.dumps({"id": f"c{i}", "rep": r, "score": 0.8, "model": "m1", "usage": {"input_tokens": 100, "output_tokens": 50, "cache_write_tokens": 0, "cache_read_tokens": 1000}}) + "\n" for r in range(3) for i in range(10)))
        prices_j = json.dumps({"m1": {"input_per_token": 0.0001, "output_per_token": 0.0002, "cache_write_per_token": 0.0005, "cache_read_per_token": 0.00001}})
        r_cache = _run_helper(["pool-confirm", "--target", "cost_usd", "--direction", "lower", "--baseline-results", str(cache_b), "--best-results", str(cache_g), "--min-delta", "0.05", "--prices-json", prices_j])
        self.assertEqual(r_cache.returncode, 0, r_cache.stderr)
        pc_c = json.loads(r_cache.stdout)
        self.assertEqual(pc_c["merge_recommendation"], "merge")
        self.assertLess(pc_c["delta"], -0.4)

        # pool-confirm also auto-loads prices from --config when --prices-json is omitted
        cfg_prices = self.tdir / "cfg_prices.json"
        cfg_prices.write_text(json.dumps({"prices": json.loads(prices_j)}))
        r_cfg_p = _run_helper(["pool-confirm", "--config", str(cfg_prices), "--target", "cost_usd", "--direction", "lower", "--baseline-results", str(cache_b), "--best-results", str(cache_g), "--min-delta", "0.05"])
        self.assertEqual(r_cfg_p.returncode, 0, r_cfg_p.stderr)
        self.assertEqual(json.loads(r_cfg_p.stdout)["merge_recommendation"], "merge")

        # Denominator artifact in pool-confirm: candidate drops hard 0.0 cases so unpaired delta jumps
        # while paired delta on shared cases is tiny (+0.005 < min_delta=0.05) -> MUST NOT merge!
        b_den = self.tdir / "den_base.jsonl"
        c_den = self.tdir / "den_cand.jsonl"
        b_den.write_text("".join(
            json.dumps({"id": f"c{i}", "rep": r, "score": 0.0 if i < 4 else 0.80}) + "\n"
            for r in range(3) for i in range(10)
        ))
        c_den.write_text("".join(
            json.dumps({"id": f"c{i}", "rep": r, "score": 0.805}) + "\n"
            for r in range(3) for i in range(4, 10)
        ))
        r_den = _run_helper(["pool-confirm", "--baseline-results", str(b_den), "--best-results", str(c_den), "--min-delta", "0.05"])
        self.assertEqual(r_den.returncode, 0, r_den.stderr)
        den = json.loads(r_den.stdout)
        self.assertTrue(den["denominator_artifact"])
        self.assertNotEqual(den["merge_recommendation"], "merge")

        # Even a 1-case drop with paired_vs_full_gap < min_delta must still be flagged as a denominator artifact in pool-confirm
        c_drop1_pc = self.tdir / "den_cand_drop1.jsonl"
        c_drop1_pc.write_text("".join(
            json.dumps({"id": f"c{i}", "rep": r, "score": 1.0}) + "\n"
            for r in range(3) for i in range(1, 10)
        ))
        r_den1 = _run_helper(["pool-confirm", "--baseline-results", str(b_den), "--best-results", str(c_drop1_pc), "--min-delta", "0.20"])
        self.assertEqual(r_den1.returncode, 0, r_den1.stderr)
        den1 = json.loads(r_den1.stdout)
        self.assertTrue(den1["denominator_artifact"])
        self.assertEqual(den1["missing_in_best"], ["c0"])
        self.assertEqual(den1["merge_recommendation"], "do_not_merge_regression")

    def test_finish_iteration_composite_flow(self) -> None:
        pcm0 = {f"c{i}": (0.0 if i < 6 else 1.0) for i in range(10)}
        pcm_small_win = {f"c{i}": (0.0 if i < 5 else 1.0) for i in range(10)}
        pcm_big_jump = {f"c{i}": (0.0 if i < 2 else 1.0) for i in range(10)}

        base = {
            "dataset_id": "v1", "mean": 0.4, "stdev": 0.0, "runs": 3, "scored": 10,
            "excluded": 0, "errored": 0, "errored_cases": 0, "truncated": 0,
            "latency_p50": 1.2, "latency_p95": 1.8, "per_case_means": pcm0,
            "usage": {"latency_ms_mean": 1200.0, "latency_ms_p95": 1800.0, "input_tokens_mean": 50.0, "output_tokens_mean": 10.0, "cost_usd_mean": 0.01},
        }
        cand_sm = {**base, "mean": 0.5, "latency_p50": 1.1, "per_case_means": pcm_small_win}
        cand_big = {**base, "mean": 0.8, "per_case_means": pcm_big_jump}

        bv = self._wj("fi_bv.json", base)
        cv_sm = self._wj("fi_cv_sm.json", cand_sm)
        bt = self._wj("fi_bt.json", {**base, "dataset_id": "t1"})
        ct_sm = self._wj("fi_ct_sm.json", {**cand_sm, "dataset_id": "t1"})
        cv_big = self._wj("fi_cv_big.json", cand_big)
        ct_big = self._wj("fi_ct_big.json", {**cand_big, "dataset_id": "t1"})

        val_jsonl = self.tdir / "cand_val.jsonl"
        test_jsonl = self.tdir / "cand_test.jsonl"
        val_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v}) + "\n" for r in range(3) for k, v in pcm_small_win.items()))
        test_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v}) + "\n" for r in range(3) for k, v in pcm_small_win.items()))

        cfg = self.tdir / "fi_config.json"
        cfg.write_text(json.dumps({
            "dd_auto_experiment_id": "exp-fi",
            "split_mode": "val_test",
            "goal": {"target": "score", "direction": "higher", "hold": []},
            "min_delta": 0.02,
            "max_iterations": 4,
            "files_to_optimize": ["app/retriever.py"],
            "iteration_results": [{
                "iteration": 0, "decision": "baseline", "basis": "baseline", "sha": "0" * 40,
                "val": {"after": 0.4}, "test": {"after": 0.4, "scored": 10, "excluded": 0, "errored": 0},
                "time_start": "2026-10-01T00:00:00Z", "time_end": "2026-10-01T00:01:00Z",
            }],
        }))

        # 1. Missing raw JSONL files hard-fail (never silently bypass verify-mean)
        r_missing = _run_helper([
            "finish-iteration", "--config", str(cfg), "--iteration", "1", "--sha", "1" * 40,
            "--change", "fix query", "--time-start", "2026-10-01T00:01:00Z", "--time-end", "2026-10-01T00:02:00Z",
            "--best-val", bv, "--cand-val", cv_sm, "--best-test", bt, "--cand-test", ct_sm,
        ])
        self.assertNotEqual(r_missing.returncode, 0)
        self.assertEqual(len(json.loads(cfg.read_text())["iteration_results"]), 1)

        # 2. Verify-mean mismatch hard-fails BEFORE mutating config.json
        bad_jsonl = self.tdir / "bad_test.jsonl"
        bad_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": 0.9}) + "\n" for r in range(3) for k in pcm_small_win))
        r_bad = _run_helper([
            "finish-iteration", "--config", str(cfg), "--iteration", "1", "--sha", "1" * 40,
            "--change", "fix query", "--time-start", "2026-10-01T00:01:00Z", "--time-end", "2026-10-01T00:02:00Z",
            "--best-val", bv, "--cand-val", cv_sm, "--best-test", bt, "--cand-test", ct_sm,
            "--cand-val-jsonl", str(val_jsonl), "--cand-test-jsonl", str(bad_jsonl),
        ])
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertEqual(len(json.loads(cfg.read_text())["iteration_results"]), 1)

        # 3. Suspicious jump (+0.40 > 0.15) pauses with needs_suspicion_check without mutating config.json
        big_jsonl = self.tdir / "big.jsonl"
        big_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v}) + "\n" for r in range(3) for k, v in pcm_big_jump.items()))
        r_susp = _run_helper([
            "finish-iteration", "--config", str(cfg), "--iteration", "1", "--sha", "1" * 40,
            "--change", "big jump", "--time-start", "2026-10-01T00:01:00Z", "--time-end", "2026-10-01T00:02:00Z",
            "--best-val", bv, "--cand-val", cv_big, "--best-test", bt, "--cand-test", ct_big,
            "--cand-val-jsonl", str(big_jsonl), "--cand-test-jsonl", str(big_jsonl),
        ])
        self.assertEqual(r_susp.returncode, 0, r_susp.stderr)
        self.assertEqual(json.loads(r_susp.stdout)["status"], "needs_suspicion_check")
        self.assertEqual(len(json.loads(cfg.read_text())["iteration_results"]), 1)

        # 4. Clean happy path executes all 7 steps in one call
        payload_out = self.tdir / "payload.json"
        r_ok = _run_helper([
            "finish-iteration", "--config", str(cfg), "--iteration", "1", "--sha", "a" * 40,
            "--change", "fix retriever filter", "--lever-layer", "retrieval", "--change-class", "REQUIRED",
            "--time-start", "2026-10-01T00:01:00Z", "--time-end", "2026-10-01T00:02:00Z",
            "--best-val", bv, "--cand-val", cv_sm, "--best-test", bt, "--cand-test", ct_sm,
            "--cand-val-jsonl", str(val_jsonl), "--cand-test-jsonl", str(test_jsonl),
            "--payload-out", str(payload_out),
        ])
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        fi = json.loads(r_ok.stdout)
        self.assertEqual(fi["status"], "recorded")
        self.assertTrue(fi["verify_mean"]["val"]["ok"] and fi["verify_mean"]["test"]["ok"])
        self.assertEqual(len(fi["audit"]["flipped_up"]), 1)
        self.assertEqual((fi["result"]["decision"], fi["result"]["basis"], fi["result"]["latency_p50"]), ("kept", "significant", 1.1))
        self.assertEqual((fi["record"]["best_iteration"], fi["record"]["best_score"]), (1, 0.5))
        self.assertEqual(fi["stop_check"]["action"], "continue")
        self.assertTrue((self.tdir / "result.json").exists())
        self.assertTrue((self.tdir / "narrative.md").exists())
        self.assertIn("1.10", (self.tdir / "narrative.md").read_text())
        self.assertTrue(payload_out.exists())
        self.assertIn("lever_layer:retrieval", json.loads(payload_out.read_text())["metrics"][0]["tags"])

        # 5. Retrying finish-iteration for the same iteration is idempotent (replaces row, no duplicate count)
        r_retry = _run_helper([
            "finish-iteration", "--config", str(cfg), "--iteration", "1", "--sha", "a" * 40,
            "--change", "fix retriever filter (retry)", "--lever-layer", "retrieval",
            "--time-start", "2026-10-01T00:01:00Z", "--time-end", "2026-10-01T00:02:00Z",
            "--best-val", bv, "--cand-val", cv_sm, "--best-test", bt, "--cand-test", ct_sm,
            "--cand-val-jsonl", str(val_jsonl), "--cand-test-jsonl", str(test_jsonl),
        ])
        self.assertEqual(r_retry.returncode, 0, r_retry.stderr)
        self.assertEqual(len(json.loads(cfg.read_text())["iteration_results"]), 2)
        self.assertEqual(json.loads(r_retry.stdout)["stop_check"]["improvement_iterations_done"], 1)

    def test_init_baseline_composite_flow(self) -> None:
        pcm_v = {f"v{i}": (1.0 if i < 4 else 0.0) for i in range(10)}
        pcm_t = {f"t{i}": (1.0 if i < 4 else 0.0) for i in range(10)}
        cost_t = {f"t{i}": 0.025 for i in range(10)}
        cost_v = {f"v{i}": 0.025 for i in range(10)}

        v_std = self._wj("ib_v.json", {
            "dataset_id": "dv", "mean": 0.4, "stdev": 0.0, "runs": 3, "scored": 10,
            "excluded": 0, "errored": 0, "errored_cases": 0, "truncated": 0, "latency_p50": 0.5,
            "per_case_means": pcm_v,
            "metric_stats": {
                "score": {"mean": 0.4, "stdev": 0.0, "run_means": [0.4] * 3, "per_case_means": pcm_v},
                "cost_usd": {"mean": 0.025, "stdev": 0.0, "run_means": [0.025] * 3, "per_case_means": cost_v},
            },
            "usage": {"latency_ms_mean": 500.0, "latency_ms_p95": 700.0, "cost_usd_mean": 0.025},
        })
        t_std = self._wj("ib_t.json", {
            "dataset_id": "dt", "mean": 0.4, "stdev": 0.0, "runs": 3, "scored": 10,
            "excluded": 0, "errored": 0, "errored_cases": 0, "truncated": 0, "latency_p50": 0.5,
            "per_case_means": pcm_t,
            "metric_stats": {
                "score": {"mean": 0.4, "stdev": 0.0, "run_means": [0.4] * 3, "per_case_means": pcm_t},
                "cost_usd": {"mean": 0.025, "stdev": 0.0, "run_means": [0.025] * 3, "per_case_means": cost_t},
            },
            "usage": {"latency_ms_mean": 500.0, "latency_ms_p95": 700.0, "cost_usd_mean": 0.025},
        })
        v_jsonl = self.tdir / "ib_v.jsonl"
        t_jsonl = self.tdir / "ib_t.jsonl"
        v_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v, "usage": {"cost_usd": 0.025}, "signals": {"hit": v > 0}}) + "\n" for r in range(3) for k, v in pcm_v.items()))
        t_jsonl.write_text("".join(json.dumps({"id": k, "rep": r, "score": v, "usage": {"cost_usd": 0.025}}) + "\n" for r in range(3) for k, v in pcm_t.items()))

        cfg = self.tdir / "ib_config.json"
        cfg.write_text(json.dumps({
            "start_sha": "0" * 40,
            "dd_auto_experiment_id": "exp-ib",
            "split_mode": "val_test",
            "goal": {"target": "cost_usd", "direction": "lower", "hold": ["score"]},
            "min_shippable_delta": 0.002,
            "max_iterations": 4,
            "max_runs": 5,
            "iteration_results": [],
        }))

        # 1. Missing raw JSONL files hard-fail (never silently bypass verify-mean)
        self.assertNotEqual(_run_helper(["init-baseline", "--config", str(cfg), "--val-stdout", v_std, "--test-stdout", t_std]).returncode, 0)

        # 2. Noisy pilot (runs=3, stdev=0.01) triggers needs_rerun_at_derived_runs without mutating config
        t_noisy = self._wj("ib_t_noisy.json", {**json.loads(Path(t_std).read_text()), "metric_stats": {
            "score": {"mean": 0.4, "stdev": 0.0, "run_means": [0.4] * 3, "per_case_means": pcm_t},
            "cost_usd": {"mean": 0.025, "stdev": 0.01, "run_means": [0.015, 0.025, 0.035], "per_case_means": cost_t},
        }})
        r_rr = _run_helper(["init-baseline", "--config", str(cfg), "--val-stdout", v_std, "--test-stdout", t_noisy, "--val-jsonl", str(v_jsonl), "--test-jsonl", str(t_jsonl)])
        self.assertEqual(r_rr.returncode, 0, r_rr.stderr)
        self.assertEqual(json.loads(r_rr.stdout)["status"], "needs_rerun_at_derived_runs")
        self.assertEqual(len(json.loads(cfg.read_text())["iteration_results"]), 0)

        # 3. Clean cost_usd baseline calibrates relative min_delta + score guardrail floor, records iter 0,
        # renders narrative, and builds quality-preserving submit_payload in ONE call!
        payload_out = self.tdir / "ib_payload.json"
        r_ok = _run_helper([
            "init-baseline", "--config", str(cfg),
            "--val-stdout", v_std, "--test-stdout", t_std,
            "--val-jsonl", str(v_jsonl), "--test-jsonl", str(t_jsonl),
            "--time-start", "2026-10-01T00:00:00Z", "--time-end", "2026-10-01T00:01:00Z",
            "--payload-out", str(payload_out),
        ])
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        ib = json.loads(r_ok.stdout)
        self.assertEqual(ib["status"], "recorded")
        self.assertAlmostEqual(ib["calibration"]["min_delta"], 0.0005, places=6)
        self.assertIn("score", ib["calibration"]["guardrail_floors"])
        self.assertEqual(ib["signals"]["passing"]["count"], 4)
        self.assertEqual(ib["record"]["best_score"], 0.4)
        self.assertAlmostEqual(ib["record"]["best_objective"], 0.025, places=6)
        self.assertEqual(ib["submit_payload"]["metrics"][0]["score_value"], 0.4)
        self.assertTrue(ib["verify_mean"]["test_cost_usd"]["ok"])
        self.assertTrue((self.tdir / "narrative.md").exists())
        self.assertTrue(payload_out.exists())

        # verify-mean also catches tampered cost_usd mean against raw rows
        self.assertNotEqual(_run_helper(["verify-mean", "--results-jsonl", str(t_jsonl), "--printed-mean", "0.010", "--target", "cost_usd"]).returncode, 0)
        self.assertEqual(_run_helper(["verify-mean", "--results-jsonl", str(t_jsonl), "--printed-mean", "0.025", "--target", "cost_usd"]).returncode, 0)


class TestHarnessTemplateParity(unittest.TestCase):
    def test_python_and_node_guards_regrade_workers_and_parity(self) -> None:
        node_bin = shutil.which("node")
        tail_token = "FINAL_TAIL_TOKEN"
        py_src = (REFS_DIR / "eval_harness_template.py").read_text()
        mjs_src = (REFS_DIR / "eval_harness_template.mjs").read_text()

        py_wired = py_src.replace(
            'raise NotImplementedError("wire generate to the real code under test")',
            f'''assert not any(k in line for k in REFERENCE_FIELDS), f"leaked ref: {{line.keys()}}"
    if line["id"] == "excl":
        return None
    if line["id"] == "err":
        raise HarnessError("timeout", "sim timeout")
    if line["id"] == "trunc":
        return {{"output": "half", "model": "m1", "usage": {{"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.001}}, "latency_s": 0.25, "stop_reason": "max_tokens", "refusal": False}}
    if line["id"] == "refuse":
        return {{"output": "no", "model": "m1", "usage": {{"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.001}}, "latency_s": 0.2, "stop_reason": "end_turn", "refusal": True}}
    return {{"output": ("x" * 700) + "{tail_token}", "model": "m1", "usage": {{"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.001}}, "latency_s": 0.1, "stop_reason": "end_turn", "refusal": False, "signals": {{"tools_called": ["search"], "retrieved_count": 3}}}}''',
        ).replace(
            'raise NotImplementedError("wire grade to a real ground-truth check or LLM-as-judge call")',
            f'''assert "expected_output" in line
    if line["id"] == "ok1":
        assert generation.get("signals", {{}}).get("retrieved_count") == 3
    return (1.0 if "{tail_token}" in generation["output"] else 0.0, "checked")''',
        )

        mjs_wired = mjs_src.replace(
            'throw new Error("wire generate to the real code under test");',
            f'''for (const k of REFERENCE_FIELDS) {{ if (k in line) throw new Error("leaked ref: " + k); }}
  if (line.id === "excl") return null;
  if (line.id === "err") throw new HarnessError("timeout", "sim timeout");
  if (line.id === "trunc") return {{ output: "half", model: "m1", usage: {{ input_tokens: 10, output_tokens: 5, cost_usd: 0.001 }}, latency_s: 0.25, stop_reason: "max_tokens", refusal: false }};
  if (line.id === "refuse") return {{ output: "no", model: "m1", usage: {{ input_tokens: 10, output_tokens: 5, cost_usd: 0.001 }}, latency_s: 0.2, stop_reason: "end_turn", refusal: true }};
  return {{ output: "x".repeat(700) + "{tail_token}", model: "m1", usage: {{ input_tokens: 10, output_tokens: 5, cost_usd: 0.001 }}, latency_s: 0.1, stop_reason: "end_turn", refusal: false, signals: {{ tools_called: ["search"], retrieved_count: 3 }} }};''',
        ).replace(
            'throw new Error("wire grade to a real ground-truth check or LLM-as-judge call");',
            f'''if (!("expected_output" in line)) throw new Error("missing ref");
  if (line.id === "ok1" && (!generation.signals || generation.signals.retrieved_count !== 3)) throw new Error("missing signals");
  return [generation.output.includes("{tail_token}") ? 1.0 : 0.0, "checked"];''',
        )

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            (tdir / "cache").mkdir()
            (tdir / "holdout" / "cache").mkdir(parents=True)
            (tdir / "eval_harness.py").write_text(py_wired)
            (tdir / "eval_harness.mjs").write_text(mjs_wired)
            (tdir / "config.json").write_text(json.dumps({
                "val_dataset_id": "ds-val", "select_dataset_id": "ds-sel", "test_dataset_id": "ds-test",
                "val_case_count": 5, "select_case_count": 5, "test_case_count": 5, "grader_version": 2,
                "prices": {"m1": {"input_per_token": 0.0001, "output_per_token": 0.0002}},
            }))

            def mk_rows(split: str) -> str:
                return "".join(
                    json.dumps({"id": cid, "split": split, "input": f"in-{cid}", "expected_output": f"gold-{cid}"}) + "\n"
                    for cid in ("ok1", "excl", "err", "trunc", "refuse")
                )

            (tdir / "cache" / "ds-val.jsonl").write_text(mk_rows("val"))
            (tdir / "holdout" / "cache" / "ds-sel.jsonl").write_text(mk_rows("select"))
            (tdir / "holdout" / "cache" / "ds-test.jsonl").write_text(mk_rows("test"))

            def run(cmd: list[str], extra: dict[str, str]) -> subprocess.CompletedProcess:
                env = {k: v for k, v in os.environ.items() if not k.startswith("AUTO_EXP_")}
                env.update(extra)
                return subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True)

            cmds = [("py", [sys.executable, "eval_harness.py"])]
            if node_bin:
                cmds.append(("mjs", [node_bin, "eval_harness.mjs"]))

            outputs = {}
            for label, cmd in cmds:
                # Guards must fail (including invalid non-numeric AUTO_EXP_RUNS / AUTO_EXP_WORKERS)
                self.assertNotEqual(run(cmd, {"AUTO_EXP_DATASET_ID": "ds-test"}).returncode, 0)
                self.assertNotEqual(run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_DATA": str(tdir / "holdout/cache/ds-test.jsonl")}).returncode, 0)
                self.assertNotEqual(run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-val"}).returncode, 0)
                self.assertNotEqual(run(cmd, {"AUTO_EXP_SPLIT": "select", "AUTO_EXP_DATASET_ID": "ds-test"}).returncode, 0)
                self.assertNotEqual(run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "abc"}).returncode, 0)
                self.assertNotEqual(run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_WORKERS": "abc"}).returncode, 0)

                # Full run with AUTO_EXP_WORKERS=4 on test + select (and empty AUTO_EXP_RUNS falls back to default 3)
                r_empty_env = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "", "AUTO_EXP_WORKERS": ""})
                self.assertEqual(r_empty_env.returncode, 0, f"{label} empty env: {r_empty_env.stderr}")
                self.assertEqual(json.loads(r_empty_env.stdout)["runs"], 3)
                for sp, ds in (("test", "ds-test"), ("select", "ds-sel")):
                    res = run(cmd, {"AUTO_EXP_SPLIT": sp, "AUTO_EXP_DATASET_ID": ds, "AUTO_EXP_RUNS": "3", "AUTO_EXP_WORKERS": "4", "AUTO_EXP_ITERATION": "1"})
                    self.assertEqual(res.returncode, 0, f"{label}/{sp}: {res.stderr}")
                    j = json.loads(res.stdout)
                    outputs[(label, sp)] = j
                    self.assertEqual((j["split"], j["scored"], j["excluded"], j["errored"], j["errored_cases"]), (sp, 3, 1, 3, 1))
                    # Full-output regrade preserves >700-char output, score, AND original excluded/errored profile!
                    rg = run(cmd, {"AUTO_EXP_SPLIT": sp, "AUTO_EXP_DATASET_ID": ds, "AUTO_EXP_REGRADE": "1", "AUTO_EXP_WORKERS": "4"})
                    self.assertEqual(rg.returncode, 0, rg.stderr)
                    rg_out = json.loads(rg.stdout)
                    self.assertEqual(rg_out["mean"], j["mean"])
                    self.assertEqual((rg_out["excluded"], rg_out["errored"], rg_out["errored_cases"]), (1, 3, 1))
                    self.assertTrue((tdir / "holdout" / f"errors.{sp}.jsonl").exists(), f"{label}/{sp}: regrade deleted original generation errors")
                    self.assertIn("metric_stats", j)
                    self.assertIsNotNone(j["metric_stats"]["cost_usd"])
                    self.assertIsNotNone(j["metric_stats"]["latency_s"])

            # Verify unexpected non-HarnessError exception in grade() during regrade records judge_error
            # instead of aborting the whole regrade, on BOTH Python and Node!
            py_rg_err = py_wired.replace(
                'return (1.0 if "FINAL_TAIL_TOKEN" in generation["output"] else 0.0, "checked")',
                'if REGRADE and line["id"] == "trunc": raise RuntimeError("transient client boom")\n    return (1.0 if "FINAL_TAIL_TOKEN" in generation["output"] else 0.0, "checked")',
            )
            mjs_rg_err = mjs_wired.replace(
                'return [generation.output.includes("FINAL_TAIL_TOKEN") ? 1.0 : 0.0, "checked"];',
                'if (REGRADE && line.id === "trunc") throw new Error("transient client boom");\n  return [generation.output.includes("FINAL_TAIL_TOKEN") ? 1.0 : 0.0, "checked"];',
            )
            (tdir / "eval_harness_rgerr.py").write_text(py_rg_err)
            (tdir / "eval_harness_rgerr.mjs").write_text(mjs_rg_err)
            rg_cmds = [("py", [sys.executable, "eval_harness_rgerr.py"])]
            if node_bin:
                rg_cmds.append(("mjs", [node_bin, "eval_harness_rgerr.mjs"]))
            for label, cmd in rg_cmds:
                # Seed fresh results first, then regrade with one row throwing a plain exception:
                # must record judge_error, preserve original RESULTS, write partial sidecar, AND exit non-zero
                # so the orchestrator never consumes an incomplete regrade as a completed aggregate.
                seed = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "3"})
                self.assertEqual(seed.returncode, 0, f"{label} seed: {seed.stderr}")
                rg = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_REGRADE": "1"})
                self.assertNotEqual(rg.returncode, 0, f"{label} incomplete regrade must exit non-zero")
                self.assertEqual(rg.stdout.strip(), "", f"{label} incomplete regrade must not print aggregate JSON")
                errs = [json.loads(l) for l in (tdir / "holdout" / "errors.test.jsonl").read_text().splitlines() if l.strip()]
                judge_errs = [e for e in errs if e["failure_class"] == "judge_error"]
                gen_errs = [e for e in errs if e["failure_class"] == "timeout"]
                self.assertEqual((len(judge_errs), len(gen_errs)), (3, 3), errs)
                self.assertTrue(all("trace" in e for e in judge_errs), judge_errs)
                # Source eval_results.test.jsonl must remain intact (all 9 rows preserved for retry)
                orig_rows = [json.loads(l) for l in (tdir / "holdout" / "eval_results.test.jsonl").read_text().splitlines() if l.strip()]
                self.assertEqual(len(orig_rows), 9, f"{label}: partial regrade overwrote stored outputs!")
                partial_rows = [json.loads(l) for l in (tdir / "holdout" / "eval_results.test.regrade_partial.jsonl").read_text().splitlines() if l.strip()]
                self.assertEqual(len(partial_rows), 6)  # ok1 + refuse survived across 3 reps

                # Same protection when AUTO_EXP_RESULTS points at a custom path (errors sidecar stays adjacent too)!
                custom_rg = tdir / "holdout" / f"custom_{label}.jsonl"
                shutil.copy(tdir / "holdout" / "eval_results.test.jsonl", custom_rg)
                rg_cust = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_REGRADE": "1", "AUTO_EXP_RESULTS": str(custom_rg)})
                self.assertNotEqual(rg_cust.returncode, 0, f"{label} custom incomplete regrade must exit non-zero")
                self.assertEqual(len([l for l in custom_rg.read_text().splitlines() if l.strip()]), 9)
                self.assertTrue((tdir / "holdout" / f"custom_{label}.regrade_partial.jsonl").exists())
                self.assertTrue((tdir / "holdout" / f"custom_{label}.errors.jsonl").exists())

            # Verify out-of-range / NaN / plain exception from grade() is recorded as judge_error (not harness_error or crash)
            py_badscore = py_wired.replace(
                'return (1.0 if "FINAL_TAIL_TOKEN" in generation["output"] else 0.0, "checked")',
                'if line["id"] == "trunc": return (float("nan"), "bad")\n    if line["id"] == "refuse": raise RuntimeError("judge timeout")\n    return (1.0 if "FINAL_TAIL_TOKEN" in generation["output"] else 0.0, "checked")',
            )
            mjs_badscore = mjs_wired.replace(
                'return [generation.output.includes("FINAL_TAIL_TOKEN") ? 1.0 : 0.0, "checked"];',
                'if (line.id === "trunc") return [Number.NaN, "bad"];\n  if (line.id === "refuse") throw new Error("judge timeout");\n  return [generation.output.includes("FINAL_TAIL_TOKEN") ? 1.0 : 0.0, "checked"];',
            )
            (tdir / "eval_harness_badscore.py").write_text(py_badscore)
            (tdir / "eval_harness_badscore.mjs").write_text(mjs_badscore)
            bs_cmds = [("py", [sys.executable, "eval_harness_badscore.py"])]
            if node_bin:
                bs_cmds.append(("mjs", [node_bin, "eval_harness_badscore.mjs"]))
            for label, cmd in bs_cmds:
                r_bs = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "3"})
                self.assertEqual(r_bs.returncode, 0, f"{label} badscore: {r_bs.stderr}")
                bs_j = json.loads(r_bs.stdout)
                self.assertEqual(bs_j["scored"], 1)  # only ok1 valid; trunc/refuse classified as judge_error
                self.assertEqual(bs_j["mean"], 1.0)
                self.assertEqual(bs_j["errored_cases"], 3)  # err + trunc + refuse
                bs_errs = [json.loads(l) for l in (tdir / "holdout" / "errors.test.jsonl").read_text().splitlines() if l.strip()]
                refuse_errs = [e for e in bs_errs if e["id"] == "refuse"]
                self.assertTrue(refuse_errs and all(e["failure_class"] == "judge_error" for e in refuse_errs), refuse_errs)
                # Regrading with a fixed grader must still preserve original judge_error rows that have no stored output in RESULTS
                rg_fixed = run([sys.executable, "eval_harness.py"] if label == "py" else [node_bin, "eval_harness.mjs"], {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_REGRADE": "1"})
                self.assertEqual(rg_fixed.returncode, 0, f"{label} fixed regrade: {rg_fixed.stderr}")
                rg_fj = json.loads(rg_fixed.stdout)
                self.assertEqual((rg_fj["excluded"], rg_fj["errored_cases"]), (1, 3))
                # Regrading against a truncated cache (missing stored id or wrong case count) must fail fast
                trunc_cache = tdir / "holdout" / f"trunc_{label}.jsonl"
                trunc_cache.write_text(json.dumps({"id": "excl", "split": "test", "input": "x", "expected_output": "g"}) + "\n")
                rg_trunc = run([sys.executable, "eval_harness.py"] if label == "py" else [node_bin, "eval_harness.mjs"], {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATA": str(trunc_cache), "AUTO_EXP_REGRADE": "1"})
                self.assertNotEqual(rg_trunc.returncode, 0, f"{label}: regrade against truncated cache must fail")

            # Verify {"output": None} is classified as parse_error (NOT silently excluded) on BOTH runtimes
            py_nullout = py_wired.replace(
                'if line["id"] == "trunc":',
                'if line["id"] == "refuse": return {"output": None, "model": "m1"}\n    if line["id"] == "trunc":',
            )
            mjs_nullout = mjs_wired.replace(
                'if (line.id === "trunc")',
                'if (line.id === "refuse") return { output: null, model: "m1" };\n  if (line.id === "trunc")',
            )
            (tdir / "eval_harness_nullout.py").write_text(py_nullout)
            (tdir / "eval_harness_nullout.mjs").write_text(mjs_nullout)
            no_cmds = [("py", [sys.executable, "eval_harness_nullout.py"])]
            if node_bin:
                no_cmds.append(("mjs", [node_bin, "eval_harness_nullout.mjs"]))
            for label, cmd in no_cmds:
                r_no = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "3"})
                self.assertEqual(r_no.returncode, 0, f"{label} nullout: {r_no.stderr}")
                no_j = json.loads(r_no.stdout)
                self.assertEqual(no_j["excluded"], 1)  # only `excl` returning None directly
                self.assertEqual(no_j["errored_cases"], 2)  # `err` + `refuse` (parse_error)
                no_errs = [json.loads(l) for l in (tdir / "holdout" / "errors.test.jsonl").read_text().splitlines() if l.strip()]
                ref_errs = [e for e in no_errs if e["id"] == "refuse"]
                self.assertTrue(ref_errs and all(e["failure_class"] == "parse_error" for e in ref_errs), ref_errs)

            # Verify token-only usage (no explicit usage.cost_usd) is priced from config.json.prices on BOTH runtimes
            py_tokonly = py_wired.replace(', "cost_usd": 0.001', "")
            mjs_tokonly = mjs_wired.replace(", cost_usd: 0.001", "")
            (tdir / "eval_harness_tokonly.py").write_text(py_tokonly)
            (tdir / "eval_harness_tokonly.mjs").write_text(mjs_tokonly)
            tok_cmds = [("py", [sys.executable, "eval_harness_tokonly.py"])]
            if node_bin:
                tok_cmds.append(("mjs", [node_bin, "eval_harness_tokonly.mjs"]))
            for label, cmd in tok_cmds:
                r_tok = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "3"})
                self.assertEqual(r_tok.returncode, 0, f"{label} tokonly: {r_tok.stderr}")
                tok_j = json.loads(r_tok.stdout)
                # 10 * 0.0001 + 5 * 0.0002 = 0.002
                self.assertIsNotNone(tok_j["metric_stats"]["cost_usd"], f"{label}: cost_usd should be priced from config.prices")
                self.assertAlmostEqual(tok_j["metric_stats"]["cost_usd"]["mean"], 0.002, places=6)
                self.assertAlmostEqual(tok_j["usage"]["cost_usd_mean"], 0.002, places=6)

            # Verify all-error rep flushes errors.<split>.jsonl before exiting non-zero on BOTH runtimes
            py_allerr = py_src.replace(
                'raise NotImplementedError("wire generate to the real code under test")',
                'raise HarnessError("serving_error", "all-fail boom")',
            ).replace(
                'raise NotImplementedError("wire grade to a real ground-truth check or LLM-as-judge call")',
                'return (1.0, "ok")',
            )
            mjs_allerr = mjs_src.replace(
                'throw new Error("wire generate to the real code under test");',
                'throw new HarnessError("serving_error", "all-fail boom");',
            ).replace(
                'throw new Error("wire grade to a real ground-truth check or LLM-as-judge call");',
                'return [1.0, "ok"];',
            )
            (tdir / "eval_harness_allerr.py").write_text(py_allerr)
            (tdir / "eval_harness_allerr.mjs").write_text(mjs_allerr)
            ae_cmds = [("py", [sys.executable, "eval_harness_allerr.py"])]
            if node_bin:
                ae_cmds.append(("mjs", [node_bin, "eval_harness_allerr.mjs"]))
            for label, cmd in ae_cmds:
                err_file = tdir / "holdout" / "errors.test.jsonl"
                if err_file.exists():
                    err_file.unlink()
                r_ae = run(cmd, {"AUTO_EXP_SPLIT": "test", "AUTO_EXP_DATASET_ID": "ds-test", "AUTO_EXP_RUNS": "3"})
                self.assertNotEqual(r_ae.returncode, 0)
                self.assertTrue(err_file.exists(), f"{label}: errors sidecar not flushed on all-error rep")
                ae_rows = [json.loads(l) for l in err_file.read_text().splitlines() if l.strip()]
                self.assertEqual(len(ae_rows), 5)
                self.assertTrue(all(e["failure_class"] == "serving_error" for e in ae_rows))

            if node_bin:
                for sp in ("test", "select"):
                    py_j, mjs_j = outputs[("py", sp)], outputs[("mjs", sp)]
                    self.assertEqual(set(py_j.keys()), set(mjs_j.keys()))
                    self.assertEqual(set(py_j["usage"].keys()), set(mjs_j["usage"].keys()))
                    for k in ("split", "dataset_id", "mean", "stdev", "runs", "scored", "excluded", "errored", "errored_cases", "truncated", "refusals", "per_case_means", "models_seen", "grader_version"):
                        self.assertEqual(py_j[k], mjs_j[k], f"{sp}.{k} mismatch")


if __name__ == "__main__":
    unittest.main()
