#!/usr/bin/env python3
"""Copy this to `.auto_experiment/loop_helper.py` in iteration 1, beside `stats.py`.

Deterministic CLI helper for the auto-experiment orchestrator. Moves error-prone arithmetic,
stratified splitting, 5-gram memorization scanning, mechanism-audit / keep-discard decisions,
nearest-rank quartiles, Datadog normalization-safe tag building, narrative rendering, and the
final verification gate out of prose and into tested stdlib Python.

Subcommands:
  split               Stratified deterministic corpus split + corpus-size gate
  audit-corpus        Gate 1 Tier-1 corpus checks (dupes, schema, lengths, zero split overlap)
  summarize-signals   Compare execution signals on passing vs failing rows + list failing trace_ids
  verify-mean         Gate 1 + per-iteration raw-row mean recomputation check to 1e-9
  check-climbability  Gate 3 climbability, saturation class, and val/test population check
  calibrate           Resolvable min_delta, runs, and per-guardrail floors
  check-memorization  5-gram overlap scan over git diff added lines vs val rows
  distribution        Nearest-rank five-number summary + zero/perfect counts
  audit               ID-keyed per-case flip diff + denominator guard on eval_results
  decide              3-valued mechanism audit + keep/discard matrix (val_test|three_way|all_rows)
  pool-confirm        Pool baseline + best test/confirm jsonl files & compute merge_recommendation
  record              Atomically append iteration row to config.json, advance best, compute ETA
  stop-check          Deterministic budget / plateau / stall-triage / no_change state machine
  build-tags          Datadog normalization-safe tag array for auto_experiment_score
  submit-payload      Complete ready-to-send MCP / pup payload for auto_experiment_score
  case-payloads       Batched ready-to-send payloads for auto_experiment_case_score
  render-narrative    Deterministic status table for .auto_experiment/narrative.md
  init-baseline       Composite single-call Step 2.4-2.6: verify-mean -> signals -> calibrate -> climbability -> Iter-0 record -> narrative -> payload
  finish-iteration    Composite single-call Step 4: verify-mean -> audit -> decide -> record -> narrative -> payload -> stop-check
  verify-final        Final verification gate before marking experiment completed
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
REFERENCE_FIELDS = ("expected_output", "reference", "gold", "label")
WORD_RE = re.compile(r"[a-z0-9_]+")
FLOAT_EPS = 1e-12


def _load_stats():
    stats_path = HERE / "stats.py"
    if not stats_path.exists():
        raise SystemExit(f"stats.py not found alongside loop_helper.py at {stats_path}")
    spec = importlib.util.spec_from_file_location("auto_exp_stats", stats_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _nearest_rank(sorted_vals: list[float], fraction: float) -> float:
    rank = max(1, min(len(sorted_vals), math.ceil(fraction * len(sorted_vals))))
    return round(float(sorted_vals[rank - 1]), 4)


def compute_distribution(per_case_means: dict, basis: str) -> dict:
    vals = sorted(float(v) for v in per_case_means.values())
    if not vals:
        raise SystemExit("cannot compute score_distribution over empty per_case_means")
    return {
        "basis": basis,
        "values": [round(v, 6) for v in vals],
        "n": len(vals),
        "zero": sum(1 for v in vals if v == 0.0),
        "perfect": sum(1 for v in vals if v == 1.0),
        "min": round(vals[0], 4),
        "q1": _nearest_rank(vals, 0.25),
        "median": _nearest_rank(vals, 0.50),
        "q3": _nearest_rank(vals, 0.75),
        "max": round(vals[-1], 4),
    }


def _row_meta(row: dict) -> dict:
    meta = row.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _pick_stratify_key(rows: list[dict], explicit: str | None) -> tuple[str, list[str]]:
    if explicit:
        return explicit, [str(r.get(explicit, _row_meta(r).get(explicit, "_missing"))) for r in rows]
    span_names = [r.get("span_name") or _row_meta(r).get("span_name") for r in rows]
    non_empty_spans = [str(s) for s in span_names if s not in (None, "")]
    if non_empty_spans and len(set(non_empty_spans)) <= max(2, min(20, len(rows) // 2)):
        return "span_name", [str(s or "_missing") for s in span_names]
    exp_vals = [r.get("expected_output") for r in rows]
    non_empty = [str(v) for v in exp_vals if v not in (None, "", [], {})]
    if non_empty and len(set(non_empty)) <= 10:
        return "expected_output", [str(v if v not in (None, "", [], {}) else "_missing") for v in exp_vals]
    lengths = [len(r.get("input") if isinstance(r.get("input"), str) else json.dumps(r.get("input"))) for r in rows]
    s_len = sorted(lengths)
    t1 = s_len[len(s_len) // 3]
    t2 = s_len[(2 * len(s_len)) // 3]
    buckets = ["short" if ln <= t1 else ("medium" if ln <= t2 else "long") for ln in lengths]
    return "input_length_tercile", buckets


def _collapse_small_strata(grouped: dict[str, list[dict]], min_size: int) -> dict[str, list[dict]]:
    """Pool singleton/tiny strata so high-cardinality keys never yield empty holdout splits."""
    collapsed: dict[str, list[dict]] = {}
    small: list[dict] = []
    for label, group in grouped.items():
        if len(group) < min_size:
            small.extend(group)
        else:
            collapsed[label] = group
    if small:
        collapsed.setdefault("_other_small_strata", []).extend(small)
    return collapsed


def cmd_split(args: argparse.Namespace) -> None:
    rows = _read_jsonl(Path(args.input))
    n = len(rows)
    if n < 10:
        raise SystemExit(
            f"corpus size gate STOP: only {n} scoreable cases (< 10). Widen the source before splitting."
        )
    if n < 30 and not args.force_split:
        if not args.all_out:
            raise SystemExit(
                f"all_rows split ({n} cases, < 30) requires --all-out so the output file is written "
                "(or pass --force-split to force a val/test split)"
            )
        stamped = [{**r, "split": "all"} for r in rows]
        _write_jsonl(Path(args.all_out), stamped)
        print(json.dumps({
            "split_mode": "all_rows",
            "corpus_count": n,
            "val_case_count": n,
            "test_case_count": 0,
            "stratify_key": None,
            "split_strata": None,
            "split_seed": args.seed,
            "small_corpus_warning": True,
        }))
        return

    if not args.val_out or not args.test_out:
        raise SystemExit("val_test/three_way split requires --val-out and --test-out")

    strat_key, strata_labels = _pick_stratify_key(rows, args.stratify_by)
    grouped: dict[str, list[dict]] = {}
    for row, label in zip(rows, strata_labels):
        grouped.setdefault(label, []).append(row)

    val_rows: list[dict] = []
    select_rows: list[dict] = []
    test_rows: list[dict] = []
    strata_counts: dict[str, dict[str, int]] = {}

    if args.three_way:
        if not args.select_out:
            raise SystemExit("--three-way requires --select-out")
        grouped = _collapse_small_strata(grouped, min_size=3)
        val_ratio = 0.5 if args.ratio is None else float(args.ratio)
        sel_ratio = float(args.select_ratio)
        if val_ratio <= 0 or sel_ratio <= 0 or (val_ratio + sel_ratio) >= 1.0:
            raise SystemExit("invalid three-way ratios: val_ratio and select_ratio must be > 0 and sum < 1")
        for label in sorted(grouped):
            ranked = sorted(
                grouped[label],
                key=lambda r: hashlib.sha256(f"{args.seed}:{r.get('id')}".encode()).hexdigest(),
            )
            m = len(ranked)
            if m >= 3:
                n_sel = max(1, round(m * sel_ratio))
                n_test = max(1, round(m * (1.0 - val_ratio - sel_ratio)))
                n_val = max(1, m - n_sel - n_test)
                # Adjust if rounding overflowed m
                while n_val + n_sel + n_test > m:
                    if n_sel > 1:
                        n_sel -= 1
                    else:
                        n_test -= 1
            elif m == 2:
                n_val, n_sel, n_test = 1, 1, 0
            else:
                n_val, n_sel, n_test = m, 0, 0
            g_val = [{**r, "split": "val"} for r in ranked[:n_val]]
            g_sel = [{**r, "split": "select"} for r in ranked[n_val : n_val + n_sel]]
            g_test = [{**r, "split": "test"} for r in ranked[n_val + n_sel :]]
            val_rows.extend(g_val)
            select_rows.extend(g_sel)
            test_rows.extend(g_test)
            strata_counts[label] = {"val": len(g_val), "select": len(g_sel), "test": len(g_test)}

        v_ids = {r.get("id") for r in val_rows}
        s_ids = {r.get("id") for r in select_rows}
        t_ids = {r.get("id") for r in test_rows}
        if (v_ids & s_ids) or (v_ids & t_ids) or (s_ids & t_ids):
            raise SystemExit("split integrity error: overlapping ids across three-way splits")
        if len(val_rows) + len(select_rows) + len(test_rows) != n:
            raise SystemExit("split sum mismatch in three-way split")
        if not val_rows or not select_rows or not test_rows:
            raise SystemExit("split integrity error: three-way split produced an empty partition")

        _write_jsonl(Path(args.val_out), val_rows)
        _write_jsonl(Path(args.select_out), select_rows)
        _write_jsonl(Path(args.test_out), test_rows)
        print(json.dumps({
            "split_mode": "three_way",
            "corpus_count": n,
            "val_case_count": len(val_rows),
            "select_case_count": len(select_rows),
            "test_case_count": len(test_rows),
            "stratify_key": strat_key,
            "split_strata": strata_counts,
            "split_seed": args.seed,
            "small_corpus_warning": n < 150,
        }))
        return

    ratio = 0.7 if args.ratio is None else float(args.ratio)
    if not (0.0 < ratio < 1.0):
        raise SystemExit(f"invalid --ratio {ratio}: must be strictly between 0 and 1")
    grouped = _collapse_small_strata(grouped, min_size=2)
    for label in sorted(grouped):
        group = grouped[label]
        ranked = sorted(
            group,
            key=lambda r: hashlib.sha256(f"{args.seed}:{r.get('id')}".encode()).hexdigest(),
        )
        n_test = min(len(ranked) - 1, max(1, round(len(ranked) * (1.0 - ratio)))) if len(ranked) >= 2 else 0
        n_val = len(ranked) - n_test
        g_val = [{**r, "split": "val"} for r in ranked[:n_val]]
        g_test = [{**r, "split": "test"} for r in ranked[n_val:]]
        val_rows.extend(g_val)
        test_rows.extend(g_test)
        strata_counts[label] = {"val": len(g_val), "test": len(g_test)}

    val_ids = {r.get("id") for r in val_rows}
    test_ids = {r.get("id") for r in test_rows}
    overlap = val_ids & test_ids
    if overlap:
        raise SystemExit(f"split integrity error: overlapping ids {sorted(overlap)[:5]}")
    if len(val_rows) + len(test_rows) != n:
        raise SystemExit(f"split sum mismatch: {len(val_rows)} + {len(test_rows)} != {n}")
    if not val_rows or not test_rows:
        raise SystemExit("split integrity error: val/test split produced an empty partition")

    _write_jsonl(Path(args.val_out), val_rows)
    _write_jsonl(Path(args.test_out), test_rows)
    print(json.dumps({
        "split_mode": "val_test",
        "corpus_count": n,
        "val_case_count": len(val_rows),
        "test_case_count": len(test_rows),
        "stratify_key": strat_key,
        "split_strata": strata_counts,
        "split_seed": args.seed,
        "small_corpus_warning": n < 50,
    }))


def cmd_audit_corpus(args: argparse.Namespace) -> None:
    split_ids: dict[str, set[str]] = {}
    split_stats: dict[str, dict] = {}
    seen_inputs: dict[str, int] = {}
    errors: list[str] = []

    for spec in args.splits:
        if "=" not in spec:
            raise SystemExit(f"expected name=path for --splits, got {spec!r}")
        name, path_str = spec.split("=", 1)
        rows = _read_jsonl(Path(path_str))
        if not rows:
            errors.append(f"{name}: split file is empty (0 rows)")
        ids: set[str] = set()
        dup_ids: set[str] = set()
        missing_id = 0
        missing_input = 0
        in_lens: list[int] = []
        ref_lens: list[int] = []
        for r in rows:
            cid = r.get("id")
            if cid in (None, ""):
                missing_id += 1
            else:
                sid = str(cid)
                if sid in ids:
                    dup_ids.add(sid)
                ids.add(sid)
            inp = r.get("input")
            if inp in (None, ""):
                missing_input += 1
            else:
                text = inp if isinstance(inp, str) else json.dumps(inp, sort_keys=True)
                in_lens.append(len(text))
                seen_inputs[text] = seen_inputs.get(text, 0) + 1
            ref = r.get("expected_output")
            if ref not in (None, "", [], {}):
                ref_lens.append(len(ref if isinstance(ref, str) else json.dumps(ref)))
        if missing_id:
            errors.append(f"{name}: {missing_id} rows missing id")
        if dup_ids:
            errors.append(f"{name}: duplicate ids within split (e.g. {sorted(dup_ids)[:5]})")
        if missing_input:
            errors.append(f"{name}: {missing_input} rows missing input")
        in_sorted = sorted(in_lens)
        split_ids[name] = ids
        split_stats[name] = {
            "rows": len(rows),
            "unique_ids": len(ids),
            "duplicate_ids": sorted(dup_ids)[:20],
            "missing_id": missing_id,
            "missing_input": missing_input,
            "input_len_min": in_sorted[0] if in_sorted else None,
            "input_len_median": in_sorted[len(in_sorted) // 2] if in_sorted else None,
            "input_len_max": in_sorted[-1] if in_sorted else None,
            "rows_with_reference": len(ref_lens),
        }

    overlap_pairs: dict[str, list[str]] = {}
    names = sorted(split_ids)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            ov = sorted(split_ids[a] & split_ids[b])
            if ov:
                overlap_pairs[f"{a}&{b}"] = ov[:20]
                errors.append(f"overlap between {a} and {b}: {len(ov)} shared ids")

    dup_inputs = sum(c - 1 for c in seen_inputs.values() if c > 1)
    total_rows = sum(s["rows"] for s in split_stats.values())
    out = {
        "ok": not errors,
        "total_rows": total_rows,
        "exact_duplicate_inputs": dup_inputs,
        "duplicate_rate": round(dup_inputs / total_rows, 4) if total_rows else 0.0,
        "overlap_ids": overlap_pairs,
        "splits": split_stats,
        "errors": errors,
    }
    print(json.dumps(out, indent=2))
    if errors:
        raise SystemExit(1)


def _summarize_signals_data(results_jsonl: Path, pass_threshold: float = 1.0) -> dict:
    """Compare execution `signals` between passing and failing rows to surface code-layer root causes."""
    rows = _read_jsonl(results_jsonl)
    if not rows:
        raise SystemExit(f"no rows in {results_jsonl}")
    threshold = float(pass_threshold)
    # Aggregate per case id (mean score across reps, merge signals from latest rep)
    by_id: dict[str, list[dict]] = {}
    for r in rows:
        by_id.setdefault(str(r["id"]), []).append(r)

    passing, failing = [], []
    failing_trace_ids: list[dict] = []
    cases_with_signals = 0
    for cid, case_rows in sorted(by_id.items()):
        mean_score = sum(float(r["score"]) for r in case_rows) / len(case_rows)
        last = case_rows[-1]
        sig = last.get("signals") if isinstance(last.get("signals"), dict) else {}
        if sig:
            cases_with_signals += 1
        entry = {"id": cid, "score_mean": mean_score, "signals": sig, "trace_id": last.get("trace_id"), "span_id": last.get("span_id")}
        if mean_score >= threshold:
            passing.append(entry)
        else:
            failing.append(entry)
            if last.get("trace_id") or sig.get("apm_trace_id"):
                failing_trace_ids.append({
                    "id": cid,
                    "score_mean": round(mean_score, 4),
                    "llmobs_trace_id": last.get("trace_id"),
                    "llmobs_span_id": last.get("span_id"),
                    "apm_trace_id": sig.get("apm_trace_id"),
                })

    def _agg_group(group: list[dict]) -> dict:
        if not group:
            return {"count": 0, "numeric_means": {}, "categorical_counts": {}, "list_item_counts": {}}
        num_buckets: dict[str, list[float]] = {}
        cat_buckets: dict[str, dict[str, int]] = {}
        list_buckets: dict[str, dict[str, int]] = {}
        for item in group:
            for k, v in item["signals"].items():
                if isinstance(v, bool):
                    cat_buckets.setdefault(k, {})[str(v).lower()] = cat_buckets.setdefault(k, {}).get(str(v).lower(), 0) + 1
                elif isinstance(v, (int, float)):
                    num_buckets.setdefault(k, []).append(float(v))
                elif isinstance(v, str):
                    cat_buckets.setdefault(k, {})[v] = cat_buckets.setdefault(k, {}).get(v, 0) + 1
                elif isinstance(v, list):
                    for el in v:
                        key = str(el)
                        list_buckets.setdefault(k, {})[key] = list_buckets.setdefault(k, {}).get(key, 0) + 1
        return {
            "count": len(group),
            "numeric_means": {k: round(sum(vs) / len(vs), 4) for k, vs in sorted(num_buckets.items())},
            "categorical_counts": {k: dict(sorted(d.items())) for k, d in sorted(cat_buckets.items())},
            "list_item_counts": {k: dict(sorted(d.items())) for k, d in sorted(list_buckets.items())},
        }

    return {
        "total_cases": len(by_id),
        "cases_with_signals": cases_with_signals,
        "pass_threshold": threshold,
        "passing": _agg_group(passing),
        "failing": _agg_group(failing),
        "failing_traces_to_inspect": failing_trace_ids[:30],
    }


def cmd_summarize_signals(args: argparse.Namespace) -> None:
    print(json.dumps(_summarize_signals_data(Path(args.results_jsonl), float(args.pass_threshold)), indent=2))


def _verify_mean_check(
    results_jsonl: Path,
    printed_mean: float,
    target: str = "score",
    prices: dict | None = None,
) -> dict:
    rows = _read_jsonl(results_jsonl)
    if not rows:
        raise SystemExit(f"no rows in {results_jsonl}")
    by_rep: dict[int, list[float]] = {}
    for row in rows:
        val = _row_metric_value(row, target, prices)
        if val is None:
            continue
        by_rep.setdefault(int(row.get("rep", 0)), []).append(val)
    rep_means = [sum(v) / len(v) for _, v in sorted(by_rep.items()) if v]
    if not rep_means:
        raise SystemExit(f"no rows with measurable target {target!r} in {results_jsonl}")
    recomputed = sum(rep_means) / len(rep_means)
    diff = abs(recomputed - printed_mean)
    ok = diff <= 1e-9
    return {
        "ok": ok,
        "target": target,
        "recomputed_mean": recomputed,
        "printed_mean": printed_mean,
        "abs_diff": diff,
        "reps": len(rep_means),
    }


def cmd_verify_mean(args: argparse.Namespace) -> None:
    prices = json.loads(args.prices_json) if args.prices_json else None
    if prices is None and args.target == "cost_usd":
        cfg_path = Path(args.config) if args.config else (HERE / "config.json")
        if cfg_path.exists():
            try:
                cfg_data = json.loads(cfg_path.read_text())
                if isinstance(cfg_data, dict) and isinstance(cfg_data.get("prices"), dict):
                    prices = cfg_data["prices"]
            except json.JSONDecodeError:
                pass
    res = _verify_mean_check(Path(args.results_jsonl), float(args.printed_mean), target=args.target, prices=prices)
    print(json.dumps(res))
    if not res["ok"]:
        raise SystemExit(1)


def _check_climbability_data(
    test_obj: dict,
    min_shippable_delta: float,
    val_obj: dict | None = None,
    target: str = "score",
    direction: str = "higher",
    split_mode: str = "val_test",
    reachable_ceiling: float | None = None,
) -> dict:
    stats = _load_stats()
    t_stats = _extract_target_stats(test_obj, target, "test_stdout")
    pcm = t_stats["per_case_means"]
    vals = [float(v) for v in pcm.values()]
    if not vals:
        raise SystemExit(f"empty per_case_means for target {target!r} in --test-stdout")
    test_mean = float(t_stats["mean"])
    nf_test = stats.noise_floor(pcm)
    higher = direction == "higher"
    min_ship = float(min_shippable_delta)

    if target == "score":
        headroom = round((1.0 - test_mean) if higher else test_mean, 4)
        v_min, v_max = min(vals), max(vals)
        if higher:
            if v_max == 0.0:
                sat = "always_zero"
            elif v_min == 1.0:
                sat = "perfect"
            elif test_mean >= 0.99 and v_min < 1.0:
                sat = "saturated"
            elif test_mean < 0.70:
                sat = "struggling"
            else:
                sat = "interesting"
        else:
            # Minimize a [0, 1] score (e.g. error/hallucination rate): 0.0 is perfect (no headroom),
            # 1.0 has full headroom (1.0) and should NOT trigger a `perfect` STOP.
            if v_max == 0.0:
                sat = "perfect"
            elif v_min == 1.0:
                sat = "always_one"
            elif test_mean <= 0.01 and v_max > 0.0:
                sat = "saturated"
            elif test_mean > 0.30:
                sat = "struggling"
            else:
                sat = "interesting"
    else:
        headroom = round(test_mean, 6) if not higher else None
        sat = "not_applicable"

    pop_check = None
    if val_obj is not None and split_mode != "all_rows":
        v_stats = _extract_target_stats(val_obj, target, "val_stdout")
        val_mean = float(v_stats["mean"])
        gap = abs(val_mean - test_mean)
        t_pop = stats.t_two_sample(test_mean, float(t_stats["stdev"]), val_mean, float(v_stats["stdev"]), int(t_stats["runs"]), int(v_stats["runs"]))
        se_runs = float(t_pop["se_diff"]) if t_pop is not None else 0.0
        # val and test are independent draws of CASES, so baseline agreement must account for
        # case-to-case sampling error (not only run-to-run jitter).
        v_vals = [float(v) for v in v_stats["per_case_means"].values()]
        t_vals = [float(v) for v in pcm.values()]
        if len(v_vals) >= 2 and len(t_vals) >= 2:
            vm = sum(v_vals) / len(v_vals)
            tm = sum(t_vals) / len(t_vals)
            v_var = sum((x - vm) ** 2 for x in v_vals) / (len(v_vals) - 1)
            t_var = sum((x - tm) ** 2 for x in t_vals) / (len(t_vals) - 1)
            se_cases = math.sqrt(v_var / len(v_vals) + t_var / len(t_vals))
            threshold = round(2.0 * max(se_cases, se_runs), 6)
        elif t_pop is not None:
            threshold = round(2.0 * se_runs, 6)
        else:
            nf_val = stats.noise_floor(v_stats["per_case_means"]) or 0.0
            threshold = round(max(nf_val, nf_test or 0.0), 6)
        agree = gap <= threshold + FLOAT_EPS
        pop_check = {
            "agree": agree,
            "val_mean": round(val_mean, 6),
            "test_mean": round(test_mean, 6),
            "gap": round(gap, 6),
            "threshold": threshold,
            "needs_redraw": not agree,
        }

    stops = []
    caveats = []
    if sat in ("always_zero", "perfect"):
        stops.append(f"saturation_class={sat}")
    if pop_check is not None and not pop_check["agree"]:
        stops.append(f"val/test baselines disagree on {target} (gap={pop_check['gap']:.4f} > {pop_check['threshold']:.4f}) — eligible for 1 split redraw")

    if sat == "saturated":
        caveats.append("metric is saturated (mean >= 0.99); consider switching goal.target to cost_usd or latency_s")
    if nf_test is not None and headroom is not None and nf_test > headroom:
        caveats.append(
            f"unpaired baseline noise_floor ({nf_test:.4f}) > headroom ({headroom:.4f}); "
            "proceeding because paired comparisons cancel per-case difficulty — rely on final paired bootstrap CI"
        )
    elif nf_test is not None and nf_test > min_ship:
        caveats.append(
            f"unpaired baseline noise_floor ({nf_test:.4f}) > min_shippable_delta ({min_ship:.4f}) at this split size; "
            "small gains near min_shippable_delta may need more cases/runs, while larger paired gains remain resolvable"
        )
    if reachable_ceiling is not None and nf_test is not None and nf_test > float(reachable_ceiling):
        caveats.append(
            f"unpaired noise_floor ({nf_test:.4f}) > census reachable_ceiling ({float(reachable_ceiling):.4f}); "
            "verify whether paired gains clear noise at confirm"
        )

    if stops:
        preflight = "STOP: " + "; ".join(stops)
    elif caveats:
        preflight = "GO with caveat: " + "; ".join(caveats)
    else:
        preflight = "GO"

    return {
        "target": target,
        "noise_floor_test": nf_test,
        "headroom": headroom,
        "reachable_ceiling": float(reachable_ceiling) if reachable_ceiling is not None else None,
        "min_shippable_delta": min_ship,
        "saturation_class": sat,
        "population_check": pop_check,
        "caveats": caveats,
        "preflight": preflight,
    }


def cmd_check_climbability(args: argparse.Namespace) -> None:
    test_obj = json.loads(Path(args.test_stdout).read_text())
    val_obj = json.loads(Path(args.val_stdout).read_text()) if args.val_stdout else None
    out = _check_climbability_data(
        test_obj=test_obj,
        min_shippable_delta=float(args.min_shippable_delta),
        val_obj=val_obj,
        target=args.target,
        direction=args.direction,
        split_mode=args.split_mode,
        reachable_ceiling=args.reachable_ceiling,
    )
    print(json.dumps(out, indent=2))


def _calibrate_data(
    val_stdev: float,
    test_stdev: float,
    max_runs: int,
    target: str = "score",
    baseline: float | None = None,
    judge_flip_rate: float = 0.0,
    guardrails_in: dict | None = None,
) -> dict:
    sigma = max(float(val_stdev), float(test_stdev))
    max_r = max(3, int(max_runs))
    flip = max(0.0, float(judge_flip_rate))

    if target == "score":
        base_floor = 0.02
        raw_min_delta = max(base_floor, flip, sigma * math.sqrt(8.0 / max_r))
        min_delta = round(raw_min_delta, 4)
        digits = 4
    else:
        if baseline is None:
            raise SystemExit(f"calibrate --target {target} requires --baseline to compute the relative 2% floor")
        base_floor = 0.02 * abs(float(baseline))
        raw_min_delta = max(base_floor, sigma * math.sqrt(8.0 / max_r))
        min_delta = round(raw_min_delta, 6)
        if min_delta == 0.0 and raw_min_delta > 0.0:
            min_delta = raw_min_delta
        digits = 6

    if sigma == 0.0 or raw_min_delta == 0.0:
        runs = 3
    else:
        raw_runs = math.ceil(8.0 * ((sigma / raw_min_delta) ** 2))
        runs = max(3, min(max_r, raw_runs))

    guardrail_floors = {}
    for metric, info in (guardrails_in or {}).items():
        base = abs(float(info["baseline"]))
        sd = abs(float(info.get("stdev", 0.0)))
        raw_floor = max(0.02 * base, sd * math.sqrt(8.0 / max_r))
        rounded_floor = round(raw_floor, 6)
        guardrail_floors[metric] = rounded_floor if (rounded_floor != 0.0 or raw_floor == 0.0) else float(f"{raw_floor:.6g}")

    if raw_min_delta > base_floor and sigma > 0:
        double_runs = max_r * 2
        raw_tighter = (
            max(base_floor, flip, sigma * math.sqrt(8.0 / double_runs))
            if target == "score"
            else max(base_floor, sigma * math.sqrt(8.0 / double_runs))
        )
        tighter = round(raw_tighter, digits)
        if tighter == 0.0 and raw_tighter > 0.0:
            tighter = float(f"{raw_tighter:.6g}")
        note = (
            f"this metric's noise (target={target}, sigma={sigma:.{digits}f}"
            + (f", judge_flip_rate={flip:.4f}" if target == "score" else "")
            + f") means the run can only confirm effects >= {min_delta:.{digits}f} at max_runs={max_r}; "
            f"raising max_runs to {double_runs} would tighten that to {tighter:.{digits}f}"
        )
    else:
        note = f"baseline noise (target={target}, sigma={sigma:.{digits}f}) resolves the {base_floor:.{digits}f} floor at runs={runs}"

    return {
        "target": target,
        "sigma": round(sigma, 6),
        "judge_flip_rate": flip if target == "score" else 0.0,
        "min_delta": min_delta,
        "runs": runs,
        "max_runs": max_r,
        "guardrail_floors": guardrail_floors,
        "resolution_note": note,
    }


def cmd_calibrate(args: argparse.Namespace) -> None:
    guardrails_in = json.loads(args.guardrails_json) if args.guardrails_json else {}
    out = _calibrate_data(
        val_stdev=float(args.val_stdev),
        test_stdev=float(args.test_stdev),
        max_runs=int(args.max_runs),
        target=args.target,
        baseline=args.baseline,
        judge_flip_rate=float(args.judge_flip_rate),
        guardrails_in=guardrails_in,
    )
    print(json.dumps(out))


def _ngrams(tokens: list[str], n: int = 5) -> set[tuple[str, ...]]:
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)} if len(tokens) >= n else set()


def cmd_check_memorization(args: argparse.Namespace) -> None:
    diff_text = sys.stdin.read() if args.diff_file == "-" else Path(args.diff_file).read_text()
    val_rows = _read_jsonl(Path(args.val_cache))
    corpus_ngrams: set[tuple[str, ...]] = set()
    for row in val_rows:
        for field in ("input",) + REFERENCE_FIELDS:
            val = row.get(field)
            if val in (None, "", [], {}):
                continue
            text = val if isinstance(val, str) else json.dumps(val)
            corpus_ngrams.update(_ngrams(WORD_RE.findall(text.lower()), 5))

    hits: list[dict] = []
    for raw_line in diff_text.splitlines():
        if not raw_line.startswith("+") or raw_line.startswith("+++"):
            continue
        added = raw_line[1:].strip()
        tokens = WORD_RE.findall(added.lower())
        if len(tokens) < 5:
            continue
        matched = _ngrams(tokens, 5) & corpus_ngrams
        if matched:
            hits.append({"line": added[:200], "matched_5gram": " ".join(sorted(matched)[0])})

    print(json.dumps({
        "checked": True,
        "hits": hits,
        "verdict": "clean" if not hits else "needs_review",
    }))


def cmd_distribution(args: argparse.Namespace) -> None:
    per_case = json.loads(args.per_case_json)
    print(json.dumps(compute_distribution(per_case, args.basis)))


def _paired_full_disagreement(best_pcm: dict, cand_pcm: dict) -> tuple[float, float, float]:
    ids = sorted(set(best_pcm) & set(cand_pcm))
    paired_delta = (
        (sum(cand_pcm[i] for i in ids) - sum(best_pcm[i] for i in ids)) / len(ids) if ids else 0.0
    )
    full_delta = (
        (sum(cand_pcm.values()) / len(cand_pcm) if cand_pcm else 0.0)
        - (sum(best_pcm.values()) / len(best_pcm) if best_pcm else 0.0)
    )
    return round(paired_delta, 6), round(full_delta, 6), round(abs(paired_delta - full_delta), 6)


def _extract_target_stats(stdout_obj: dict, target: str, label: str) -> dict:
    """Extract {mean, stdev, per_case_means, runs} for the configured goal.target."""
    if target == "score":
        ms = (stdout_obj.get("metric_stats") or {}).get("score")
        if isinstance(ms, dict):
            return {
                "mean": float(ms["mean"]),
                "stdev": float(ms["stdev"]),
                "per_case_means": ms["per_case_means"],
                "runs": int(stdout_obj.get("runs", len(ms.get("run_means") or []))),
            }
        return {
            "mean": float(stdout_obj["mean"]),
            "stdev": float(stdout_obj["stdev"]),
            "per_case_means": stdout_obj["per_case_means"],
            "runs": int(stdout_obj["runs"]),
        }
    ms = (stdout_obj.get("metric_stats") or {}).get(target)
    if not isinstance(ms, dict) or not ms.get("per_case_means"):
        raise SystemExit(
            f"{label}: goal target {target!r} was not measured (missing metric_stats.{target}); "
            "measure it in generate() / harness instead of falling back to quality score"
        )
    return {
        "mean": float(ms["mean"]),
        "stdev": float(ms["stdev"]),
        "per_case_means": ms["per_case_means"],
        "runs": len(ms.get("run_means") or []) or int(stdout_obj["runs"]),
    }


def _evaluate_guardrails_from_stdouts(
    stats_mod, best_obj: dict, cand_obj: dict, hold_floors: dict[str, float]
) -> list[dict]:
    """Deterministically evaluate held guardrails from best/candidate harness stdout objects."""
    out: list[dict] = []
    for metric, raw_floor in sorted(hold_floors.items()):
        floor = float(raw_floor)
        higher_is_better = metric == "score"
        b_m = _extract_target_stats(best_obj, metric, f"best[{metric}]")
        c_m = _extract_target_stats(cand_obj, metric, f"cand[{metric}]")
        before, after = b_m["mean"], c_m["mean"]
        delta = after - before
        ratio = round(after / before, 4) if abs(before) > FLOAT_EPS else None
        t_g = stats_mod.t_two_sample(after, c_m["stdev"], before, b_m["stdev"], c_m["runs"], b_m["runs"])
        wrong_way = (delta < -FLOAT_EPS) if higher_is_better else (delta > FLOAT_EPS)
        outside_noise = abs(delta) >= floor and (t_g is None or t_g["t_stat"] >= 2.0)
        status = "regressed" if (wrong_way and outside_noise) else ("within_noise" if wrong_way else "ok")
        out.append({
            "metric": metric,
            "before": round(before, 6),
            "after": round(after, 6),
            "ratio": ratio,
            "min_delta": floor,
            "t_stat": t_g["t_stat"] if t_g else None,
            "status": status,
        })
    return out


def _decide_dict(args: argparse.Namespace) -> dict:
    stats = _load_stats()
    min_delta = float(args.min_delta)
    higher = args.direction == "higher"
    split_mode = args.split_mode
    target = args.target

    def dir_sign(delta: float) -> float:
        return delta if higher else -delta

    manual_guardrails = json.loads(args.guardrails_json) if args.guardrails_json else []
    hold_floors = json.loads(args.hold_floors_json) if args.hold_floors_json else {}
    memorized = args.memorization_verdict == "memorized"

    def _merge_guardrails(best_obj: dict, cand_obj: dict) -> tuple[list[dict], bool]:
        computed = _evaluate_guardrails_from_stdouts(stats, best_obj, cand_obj, hold_floors) if hold_floors else []
        seen = {g.get("metric") for g in computed}
        merged = computed + [g for g in manual_guardrails if g.get("metric") not in seen]
        return merged, any(g.get("status") == "regressed" for g in merged)

    if split_mode == "all_rows":
        if not args.best_all or not args.cand_all:
            raise SystemExit("--split-mode all_rows requires --best-all and --cand-all")
        best_a = json.loads(Path(args.best_all).read_text())
        cand_a = json.loads(Path(args.cand_all).read_text())
        guardrails, guardrail_regressed = _merge_guardrails(best_a, cand_a)
        ba_t = _extract_target_stats(best_a, target, "best_all")
        ca_t = _extract_target_stats(cand_a, target, "cand_all")
        delta = ca_t["mean"] - ba_t["mean"]
        t_res = stats.t_two_sample(ca_t["mean"], ca_t["stdev"], ba_t["mean"], ba_t["stdev"], ca_t["runs"], ba_t["runs"])
        boot = stats.paired_bootstrap_delta(ba_t["per_case_means"], ca_t["per_case_means"])
        paired = stats.paired_case_test(ba_t["per_case_means"], ca_t["per_case_means"])
        sig = abs(delta) >= min_delta and (t_res is None or t_res["t_stat"] >= 2.0)

        audit_failed_reasons = []
        truncation_warnings = []
        void_error = False
        if best_a["excluded"] != cand_a["excluded"]:
            audit_failed_reasons.append(f"all excluded changed ({best_a['excluded']} -> {cand_a['excluded']})")
        if cand_a.get("truncated", 0) > best_a.get("truncated", 0):
            truncation_warnings.append(
                f"all truncated increased ({best_a.get('truncated', 0)} -> {cand_a.get('truncated', 0)}) — check clipping"
            )
        case_count = max(1, best_a["scored"] + best_a.get("errored_cases", 0))
        b_err_cases = best_a.get("errored_cases", best_a["errored"])
        c_err_cases = cand_a.get("errored_cases", cand_a["errored"])
        if c_err_cases > b_err_cases + max(1, int(0.05 * case_count)):
            void_error = True
        missing_in_cand = sorted(set(ba_t["per_case_means"]) - set(ca_t["per_case_means"]))
        if missing_in_cand:
            audit_failed_reasons.append(f"all dropped previously scored case(s): {missing_in_cand[:5]}")
        _, _, diff_gap = _paired_full_disagreement(ba_t["per_case_means"], ca_t["per_case_means"])
        if diff_gap > min_delta:
            audit_failed_reasons.append(f"all paired-vs-full delta gap {diff_gap:.4f} > min_delta {min_delta:.4f}")

        up = dir_sign(delta) > FLOAT_EPS
        down_sig = dir_sign(delta) < -FLOAT_EPS and sig
        if void_error:
            decision, is_best, basis = "no_change", False, "void_error_profile"
        elif audit_failed_reasons:
            decision, is_best, basis = "discarded", False, "audit_failed"
        elif guardrail_regressed:
            decision, is_best, basis = "discarded", False, "guardrail_regression"
        elif memorized:
            decision, is_best, basis = "discarded", False, "memorized"
        elif down_sig:
            decision, is_best, basis = "discarded", False, "regression"
        elif up:
            decision, is_best, basis = "kept", True, ("significant" if sig else "within_noise")
        else:
            decision, is_best, basis = "discarded", False, "within_noise"

        suspicion_bar = max(3.0 * min_delta, 0.15) if target == "score" else max(3.0 * min_delta, 0.15 * abs(ba_t["mean"]))
        suspicious_reason = None
        if dir_sign(delta) > suspicion_bar:
            suspicious_reason = f"in-sample {target} delta {delta:+.4f} exceeds suspicion bar ({suspicion_bar:.4f})"
        elif args.target_ceiling is not None and dir_sign(delta) > float(args.target_ceiling):
            suspicious_reason = f"in-sample {target} delta {delta:+.4f} exceeds targeted bucket ceiling ({float(args.target_ceiling):.4f})"

        score_stats = _extract_target_stats(cand_a, "score", "cand_all")
        return {
            "headline_split": "all",
            "split_mode": "all_rows",
            "target": target,
            "in_sample_warning": True,
            "grader_version": cand_a.get("grader_version", 1),
            "runs": ca_t["runs"],
            "min_delta": min_delta,
            "quality_scores": {"all": score_stats["mean"]},
            "all": {
                "dataset_id": cand_a.get("dataset_id"),
                "before": ba_t["mean"],
                "after": ca_t["mean"],
                "stdev": ca_t["stdev"],
                "delta": round(delta, 6),
                "se_diff": t_res["se_diff"] if t_res else 0.0,
                "t_stat": t_res["t_stat"] if t_res else None,
                "bootstrap": boot,
                "paired_case": paired,
                "scored": cand_a["scored"],
                "excluded": cand_a["excluded"],
                "errored": cand_a["errored"],
                "truncated": cand_a["truncated"],
            },
            "overfit_gap": None,
            "guardrails": guardrails,
            "usage": cand_a.get("usage", {}),
            "latency_p50": cand_a.get("latency_p50"),
            "latency_p95": cand_a.get("latency_p95"),
            "score_distribution": compute_distribution(score_stats["per_case_means"], "case_means_all"),
            "decision": decision,
            "significant": bool(sig),
            "is_best": is_best,
            "basis": basis,
            "audit_failed_reasons": audit_failed_reasons,
            "truncation_warnings": truncation_warnings,
            "suspicious": suspicious_reason,
            "suspicion_checked": False,
            "lever_layer": args.lever_layer,
            "n_moved": (boot or {}).get("n_moved", 0),
        }

    headline_key = "select" if split_mode == "three_way" else "test"
    best_h_path = args.best_select if split_mode == "three_way" else args.best_test
    cand_h_path = args.cand_select if split_mode == "three_way" else args.cand_test
    if not (args.best_val and args.cand_val and best_h_path and cand_h_path):
        raise SystemExit(f"--split-mode {split_mode} requires --best-val, --cand-val, --best-{headline_key}, and --cand-{headline_key}")

    best_val = json.loads(Path(args.best_val).read_text())
    cand_val = json.loads(Path(args.cand_val).read_text())
    best_test = json.loads(Path(best_h_path).read_text())
    cand_test = json.loads(Path(cand_h_path).read_text())
    guardrails, guardrail_regressed = _merge_guardrails(best_test, cand_test)

    bv_t = _extract_target_stats(best_val, target, "best_val")
    cv_t = _extract_target_stats(cand_val, target, "cand_val")
    bt_t = _extract_target_stats(best_test, target, f"best_{headline_key}")
    ct_t = _extract_target_stats(cand_test, target, f"cand_{headline_key}")

    val_delta = cv_t["mean"] - bv_t["mean"]
    test_delta = ct_t["mean"] - bt_t["mean"]
    t_val = stats.t_two_sample(cv_t["mean"], cv_t["stdev"], bv_t["mean"], bv_t["stdev"], cv_t["runs"], bv_t["runs"])
    t_test = stats.t_two_sample(ct_t["mean"], ct_t["stdev"], bt_t["mean"], bt_t["stdev"], ct_t["runs"], bt_t["runs"])
    boot_test = stats.paired_bootstrap_delta(bt_t["per_case_means"], ct_t["per_case_means"])
    paired_test = stats.paired_case_test(bt_t["per_case_means"], ct_t["per_case_means"])

    test_sig = abs(test_delta) >= min_delta and (t_test is None or t_test["t_stat"] >= 2.0)

    # 3-valued mechanism audit + truncation guard
    audit_failed_reasons = []
    truncation_warnings = []
    void_error = False
    for name, b, c, bt_m, ct_m in (
        ("val", best_val, cand_val, bv_t, cv_t),
        (headline_key, best_test, cand_test, bt_t, ct_t),
    ):
        if b["excluded"] != c["excluded"]:
            audit_failed_reasons.append(f"{name} excluded changed ({b['excluded']} -> {c['excluded']})")
        if c.get("truncated", 0) > b.get("truncated", 0):
            truncation_warnings.append(
                f"{name} truncated increased ({b.get('truncated', 0)} -> {c.get('truncated', 0)}) — check clipping"
            )
        case_count = max(1, b["scored"] + b.get("errored_cases", 0))
        b_err_cases = b.get("errored_cases", b["errored"])
        c_err_cases = c.get("errored_cases", c["errored"])
        if c_err_cases > b_err_cases + max(1, int(0.05 * case_count)):
            void_error = True
        missing_in_cand = sorted(set(bt_m["per_case_means"]) - set(ct_m["per_case_means"]))
        if missing_in_cand:
            audit_failed_reasons.append(f"{name} dropped previously scored case(s): {missing_in_cand[:5]}")
        _, _, diff_gap = _paired_full_disagreement(bt_m["per_case_means"], ct_m["per_case_means"])
        if diff_gap > min_delta:
            audit_failed_reasons.append(f"{name} paired-vs-full delta gap {diff_gap:.4f} > min_delta {min_delta:.4f}")

    # Precedence: audit_failed > guardrail_regression > memorized > regression > overfit > unreplicated > significant > within_noise
    val_up = dir_sign(val_delta) > FLOAT_EPS
    test_up = dir_sign(test_delta) > FLOAT_EPS
    test_down_sig = dir_sign(test_delta) < -FLOAT_EPS and test_sig

    if void_error:
        decision, is_best, basis = "no_change", False, "void_error_profile"
    elif audit_failed_reasons:
        decision, is_best, basis = "discarded", False, "audit_failed"
    elif guardrail_regressed:
        decision, is_best, basis = "discarded", False, "guardrail_regression"
    elif memorized:
        decision, is_best, basis = "discarded", False, "memorized"
    elif test_down_sig:
        decision, is_best, basis = "discarded", False, "regression"
    elif val_up and not test_up:
        decision, is_best, basis = "discarded", False, "overfit"
    elif test_up and not val_up:
        decision, is_best, basis = "discarded", False, "unreplicated"
    elif val_up and test_up:
        decision, is_best, basis = "kept", True, ("significant" if test_sig else "within_noise")
    else:
        decision, is_best, basis = "discarded", False, "within_noise"

    suspicion_bar = max(3.0 * min_delta, 0.15) if target == "score" else max(3.0 * min_delta, 0.15 * abs(bt_t["mean"]))
    suspicious_reason = None
    if dir_sign(test_delta) > suspicion_bar:
        suspicious_reason = f"{headline_key} {target} delta {test_delta:+.4f} exceeds suspicion bar ({suspicion_bar:.4f}) — hand-check val flips"
    elif args.target_ceiling is not None and dir_sign(test_delta) > float(args.target_ceiling):
        suspicious_reason = f"{headline_key} {target} delta {test_delta:+.4f} exceeds targeted bucket ceiling ({float(args.target_ceiling):.4f}) — hand-check val flips"

    val_score_stats = _extract_target_stats(cand_val, "score", "cand_val")
    headline_score_stats = _extract_target_stats(cand_test, "score", f"cand_{headline_key}")
    return {
        "headline_split": headline_key,
        "split_mode": split_mode,
        "target": target,
        "grader_version": cand_test.get("grader_version", 1),
        "runs": ct_t["runs"],
        "min_delta": min_delta,
        "quality_scores": {"val": val_score_stats["mean"], headline_key: headline_score_stats["mean"]},
        "val": {
            "dataset_id": cand_val.get("dataset_id"),
            "before": bv_t["mean"],
            "after": cv_t["mean"],
            "stdev": cv_t["stdev"],
            "delta": round(val_delta, 6),
            "se_diff": t_val["se_diff"] if t_val else 0.0,
            "t_stat": t_val["t_stat"] if t_val else None,
            "scored": cand_val["scored"],
            "excluded": cand_val["excluded"],
            "errored": cand_val["errored"],
            "truncated": cand_val["truncated"],
        },
        headline_key: {
            "dataset_id": cand_test.get("dataset_id"),
            "before": bt_t["mean"],
            "after": ct_t["mean"],
            "stdev": ct_t["stdev"],
            "delta": round(test_delta, 6),
            "se_diff": t_test["se_diff"] if t_test else 0.0,
            "t_stat": t_test["t_stat"] if t_test else None,
            "bootstrap": boot_test,
            "paired_case": paired_test,
            "scored": cand_test["scored"],
            "excluded": cand_test["excluded"],
            "errored": cand_test["errored"],
            "truncated": cand_test["truncated"],
        },
        "overfit_gap": round(dir_sign(val_delta) - dir_sign(test_delta), 6),
        "guardrails": guardrails,
        "usage": cand_test.get("usage", {}),
        "latency_p50": cand_test.get("latency_p50"),
        "latency_p95": cand_test.get("latency_p95"),
        # Always compute score_distribution from case QUALITY scores (not cost/latency)
        "score_distribution": compute_distribution(headline_score_stats["per_case_means"], f"case_means_{headline_key}"),
        "decision": decision,
        "significant": bool(test_sig),
        "is_best": is_best,
        "basis": basis,
        "audit_failed_reasons": audit_failed_reasons,
        "truncation_warnings": truncation_warnings,
        "suspicious": suspicious_reason,
        "suspicion_checked": False,
        "lever_layer": args.lever_layer,
        "n_moved": (boot_test or {}).get("n_moved", 0),
    }


def cmd_decide(args: argparse.Namespace) -> None:
    print(json.dumps(_decide_dict(args), indent=2))


def _row_metric_value(row: dict, target: str, prices: dict | None = None) -> float | None:
    if target == "score":
        v = row.get("score")
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if target == "latency_s":
        v = row.get("latency_s")
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if target == "cost_usd":
        usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
        if isinstance(usage.get("cost_usd"), (int, float)) and not isinstance(usage.get("cost_usd"), bool):
            return float(usage["cost_usd"])
        rate = prices.get(row.get("model")) if isinstance(prices, dict) and row.get("model") else None
        if isinstance(rate, dict):
            in_tok = usage.get("input_tokens")
            out_tok = usage.get("output_tokens")
            if (
                isinstance(in_tok, (int, float)) and not isinstance(in_tok, bool)
                and isinstance(out_tok, (int, float)) and not isinstance(out_tok, bool)
            ):
                total = (
                    float(in_tok) * float(rate.get("input_per_token", 0.0))
                    + float(out_tok) * float(rate.get("output_per_token", 0.0))
                )
                if isinstance(usage.get("cache_read_tokens"), (int, float)) and not isinstance(usage.get("cache_read_tokens"), bool):
                    total += float(usage["cache_read_tokens"]) * float(rate.get("cache_read_per_token", 0.0))
                if isinstance(usage.get("cache_write_tokens"), (int, float)) and not isinstance(usage.get("cache_write_tokens"), bool):
                    total += float(usage["cache_write_tokens"]) * float(rate.get("cache_write_per_token", 0.0))
                return total
        return None
    raise SystemExit(f"unsupported target metric: {target!r}")


def _pool_jsonl_files(paths: list[str], target: str = "score", prices: dict | None = None) -> tuple[list[float], dict[str, float]]:
    run_means: list[float] = []
    per_case: dict[str, list[float]] = {}
    for p in paths:
        rows = _read_jsonl(Path(p))
        by_rep: dict[int, list[float]] = {}
        for row in rows:
            val = _row_metric_value(row, target, prices)
            if val is None:
                continue
            rep = int(row.get("rep", 0))
            by_rep.setdefault(rep, []).append(val)
            per_case.setdefault(str(row["id"]), []).append(val)
        for rep in sorted(by_rep):
            vals = by_rep[rep]
            if vals:
                run_means.append(sum(vals) / len(vals))
    if not run_means:
        raise SystemExit(f"no rows with measurable target {target!r} across pooled files: {paths}")
    pcm = {k: round(sum(v) / len(v), 6) for k, v in per_case.items()}
    return run_means, pcm


def _pstdev(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def cmd_pool_confirm(args: argparse.Namespace) -> None:
    stats = _load_stats()
    target = args.target
    prices = json.loads(args.prices_json) if args.prices_json else None
    if prices is None:
        cfg_path = Path(args.config) if args.config else (HERE / "config.json")
        if cfg_path.exists():
            try:
                cfg_data = json.loads(cfg_path.read_text())
                if isinstance(cfg_data, dict) and isinstance(cfg_data.get("prices"), dict):
                    prices = cfg_data["prices"]
            except json.JSONDecodeError:
                pass
    base_runs, base_pcm = _pool_jsonl_files(args.baseline_results, target=target, prices=prices)
    best_runs, best_pcm = _pool_jsonl_files(args.best_results, target=target, prices=prices)

    base_mean = sum(base_runs) / len(base_runs)
    best_mean = sum(best_runs) / len(best_runs)
    base_sd = _pstdev(base_runs)
    best_sd = _pstdev(best_runs)
    delta = best_mean - base_mean
    higher = args.direction == "higher"
    dir_delta = delta if higher else -delta
    min_delta = float(args.min_delta)

    t_res = stats.t_two_sample(best_mean, best_sd, base_mean, base_sd, len(best_runs), len(base_runs))
    boot = stats.paired_bootstrap_delta(base_pcm, best_pcm)
    paired = stats.paired_case_test(base_pcm, best_pcm)
    n_moved = (boot or {}).get("n_moved", 0)

    wilson_base = (
        stats.wilson(sum(1 for v in base_pcm.values() if v == 1.0), len(base_pcm))
        if target == "score" and stats.is_binary(base_pcm) else None
    )
    wilson_best = (
        stats.wilson(sum(1 for v in best_pcm.values() if v == 1.0), len(best_pcm))
        if target == "score" and stats.is_binary(best_pcm) else None
    )

    # Evaluate held guardrails across pooled files (supports arbitrary hold_floors + legacy --hold-score-min-delta)
    hold_floors = json.loads(args.hold_floors_json) if args.hold_floors_json else {}
    if target != "score" and args.hold_score_min_delta is not None and "score" not in hold_floors:
        hold_floors["score"] = float(args.hold_score_min_delta)

    held_score_check = None
    guardrails_out: list[dict] = []
    any_guardrail_regressed = False
    for g_metric, raw_floor in sorted(hold_floors.items()):
        g_floor = float(raw_floor)
        g_higher = g_metric == "score"
        gb_runs, _ = _pool_jsonl_files(args.baseline_results, target=g_metric, prices=prices)
        gg_runs, _ = _pool_jsonl_files(args.best_results, target=g_metric, prices=prices)
        gb_m, gg_m = sum(gb_runs) / len(gb_runs), sum(gg_runs) / len(gg_runs)
        gb_sd, gg_sd = _pstdev(gb_runs), _pstdev(gg_runs)
        g_delta = gg_m - gb_m
        g_t = stats.t_two_sample(gg_m, gg_sd, gb_m, gb_sd, len(gg_runs), len(gb_runs))
        wrong_way = (g_delta < -FLOAT_EPS) if g_higher else (g_delta > FLOAT_EPS)
        outside_noise = abs(g_delta) >= g_floor and (g_t is None or g_t["t_stat"] >= 2.0)
        g_reg = wrong_way and outside_noise
        if g_reg:
            any_guardrail_regressed = True
        g_entry = {
            "metric": g_metric,
            "before": round(gb_m, 6),
            "after": round(gg_m, 6),
            "delta": round(g_delta, 6),
            "ratio": round(gg_m / gb_m, 4) if abs(gb_m) > FLOAT_EPS else None,
            "min_delta": g_floor,
            "t_stat": g_t["t_stat"] if g_t else None,
            "status": "regressed" if g_reg else ("within_noise" if wrong_way else "ok"),
        }
        guardrails_out.append(g_entry)
        if g_metric == "score":
            held_score_check = {
                "baseline_score": round(gb_m, 6),
                "best_score": round(gg_m, 6),
                "delta": round(g_delta, 6),
                "t_stat": g_t["t_stat"] if g_t else None,
                "regressed": g_reg,
            }

    paired_delta, full_case_delta, paired_vs_full_gap = _paired_full_disagreement(base_pcm, best_pcm)
    missing_in_best = sorted(set(base_pcm) - set(best_pcm))
    denominator_artifact = bool(missing_in_best) or (paired_vs_full_gap > min_delta)
    dir_paired_delta = paired_delta if higher else -paired_delta

    ci_clears = False
    if boot is not None:
        lo, hi = boot["ci_95"]
        ci_clears = (lo > 0) if higher else (hi < 0)
    t_case = (paired or {}).get("t_case")
    case_sig = (
        (not denominator_artifact)
        and ci_clears
        and (t_case is None or t_case >= 2.0)
        and n_moved > 2
        and abs(paired_delta) >= min_delta
    )

    if dir_delta <= FLOAT_EPS or dir_paired_delta <= FLOAT_EPS or any_guardrail_regressed or denominator_artifact:
        rec = "do_not_merge_regression"
    elif not case_sig:
        rec = "do_not_merge_within_noise"
    else:
        rec = "merge"

    print(json.dumps({
        "target": target,
        "dataset_id": args.dataset_id,
        "case_count": len(set(base_pcm) & set(best_pcm)),
        "scored_case_count": len(set(base_pcm) & set(best_pcm)),
        "baseline_case_count": len(base_pcm),
        "best_case_count": len(best_pcm),
        "baseline_score": round(base_mean, 6),
        "best_score": round(best_mean, 6),
        "delta": round(delta, 6),
        "paired_delta": paired_delta,
        "paired_vs_full_gap": paired_vs_full_gap,
        "missing_in_best": missing_in_best[:20],
        "denominator_artifact": denominator_artifact,
        "baseline_stdev": round(base_sd, 6),
        "best_stdev": round(best_sd, 6),
        "baseline_runs": len(base_runs),
        "best_runs": len(best_runs),
        "pooled_runs_per_side": min(len(base_runs), len(best_runs)),
        "t_stat": t_res["t_stat"] if t_res else None,
        "se_diff": t_res["se_diff"] if t_res else 0.0,
        "bootstrap": boot,
        "paired_case": paired,
        "wilson_baseline": wilson_base,
        "wilson_best": wilson_best,
        "guardrails": guardrails_out,
        "held_score_guardrail": held_score_check,
        "n_moved": n_moved,
        "merge_recommendation": rec,
    }, indent=2))


def _build_tags_list(
    res: dict,
    iteration: int,
    sha: str,
    decision: str,
    time_start_ms: int,
    time_end_ms: int,
    goal_target: str = "score",
    goal_direction: str = "higher",
    split_mode: str = "val_test",
    extra_tags: list[str] | None = None,
) -> list[str]:
    tags = [
        f"iteration:{iteration}",
        f"git.commit.sha:{sha.lower()}",
        f"decision:{decision.lower()}",
        f"basis:{str(res.get('basis') or decision).lower()}",
        f"goal_target:{goal_target.lower()}",
        f"goal_direction:{goal_direction.lower()}",
        f"grader_version:{int(res.get('grader_version', 1))}",
        f"time_start_ms:{int(time_start_ms)}",
        f"time_end_ms:{int(time_end_ms)}",
    ]
    if extra_tags:
        tags.extend(t.lower() for t in extra_tags)
    if decision == "no_change":
        return tags

    sm = res.get("split_mode") or split_mode
    default_split = "all" if sm == "all_rows" else ("select" if sm == "three_way" else "test")
    split = res.get("headline_split") or default_split
    target = str(res.get("target") or goal_target or "score").lower()
    q_scores = res.get("quality_scores") if isinstance(res.get("quality_scores"), dict) else {}
    tags.extend([f"split:{split}", f"split_mode:{sm}"])
    if sm == "val_test" and "val" in res and "test" in res:
        val_q = q_scores.get("val", res["val"]["after"])
        test_q = q_scores.get("test", res["test"]["after"])
        tags.append(f"val_score:{float(val_q):.4f}")
        tags.append(f"test_score:{float(test_q):.4f}")
    elif sm == "three_way" and "val" in res and "select" in res:
        val_q = q_scores.get("val", res["val"]["after"])
        sel_q = q_scores.get("select", res["select"]["after"])
        tags.append(f"val_score:{float(val_q):.4f}")
        tags.append(f"select_score:{float(sel_q):.4f}")
    if target != "score":
        tblock_obj = res[split] if split in res else res.get("select") or res.get("test") or res.get("all") or {}
        if isinstance(tblock_obj.get("after"), (int, float)):
            tags.append(f"objective_{target}:{float(tblock_obj['after']):.6f}")

    if iteration > 0:
        tblock = res[split] if split in res else res.get("select") or res.get("test") or res.get("all") or {}
        delta = float(tblock.get("delta", 0.0))
        sign = "pos" if delta > FLOAT_EPS else ("neg" if delta < -FLOAT_EPS else "zero")
        t_stat = "null" if tblock.get("t_stat") is None else f"{tblock['t_stat']:.4f}"
        tags.extend([
            f"delta_vs_best:{abs(delta):.4f}",
            f"delta_sign:{sign}",
            f"t_stat:{t_stat}",
            f"significant:{str(bool(res.get('significant'))).lower()}",
            f"n_moved:{int(res.get('n_moved', 0))}",
        ])
        if sm in ("val_test", "three_way"):
            gap = float(res.get("overfit_gap", 0.0))
            gsign = "pos" if gap > FLOAT_EPS else ("neg" if gap < -FLOAT_EPS else "zero")
            tags.extend([f"overfit_gap:{abs(gap):.4f}", f"overfit_gap_sign:{gsign}"])

    for g in res.get("guardrails") or []:
        m = str(g["metric"]).lower()
        if isinstance(g.get("ratio"), (int, float)):
            tags.append(f"hold_{m}_ratio:{float(g['ratio']):.4f}")
        tags.append(f"hold_{m}_status:{str(g['status']).lower()}")

    tags.append(f"suspicious:{str(bool(res.get('suspicious'))).lower()}")
    if res.get("lever_layer"):
        tags.append(f"lever_layer:{str(res['lever_layer']).lower()}")

    dist = res.get("score_distribution")
    if dist:
        tags.extend([
            f"dist_basis:{dist['basis']}",
            f"dist_n:{int(dist['n'])}",
            f"dist_zero:{int(dist['zero'])}",
            f"dist_perfect:{int(dist['perfect'])}",
            f"dist_min:{float(dist['min']):.4f}",
            f"dist_q1:{float(dist['q1']):.4f}",
            f"dist_median:{float(dist['median']):.4f}",
            f"dist_q3:{float(dist['q3']):.4f}",
            f"dist_max:{float(dist['max']):.4f}",
        ])

    usage = res.get("usage") or {}
    if isinstance(usage.get("latency_ms_mean"), (int, float)):
        tags.append(f"latency_ms_mean:{int(round(usage['latency_ms_mean']))}")
    if isinstance(usage.get("latency_ms_p95"), (int, float)):
        tags.append(f"latency_ms_p95:{int(round(usage['latency_ms_p95']))}")
    if isinstance(usage.get("input_tokens_mean"), (int, float)) and isinstance(usage.get("output_tokens_mean"), (int, float)):
        tags.append(f"tokens_per_case:{int(round(usage['input_tokens_mean'] + usage['output_tokens_mean']))}")
    if isinstance(usage.get("cost_usd_mean"), (int, float)):
        tags.append(f"cost_usd_per_case:{usage['cost_usd_mean']:.6f}")
    return tags


def cmd_build_tags(args: argparse.Namespace) -> None:
    res = json.loads(Path(args.result).read_text())
    tags = _build_tags_list(
        res, int(args.iteration), args.sha, args.decision,
        int(args.time_start_ms), int(args.time_end_ms),
        args.goal_target, args.goal_direction, args.split_mode,
    )
    print(json.dumps(tags))


def _load_per_case_means(path: Path) -> dict[str, float]:
    raw = path.read_text().strip()
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        obj = None
    if isinstance(obj, dict) and "per_case_means" in obj:
        return {str(k): float(v) for k, v in obj["per_case_means"].items()}
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    grouped: dict[str, list[float]] = {}
    for row in rows:
        grouped.setdefault(str(row["id"]), []).append(float(row["score"]))
    return {k: round(sum(v) / len(v), 6) for k, v in grouped.items()}


def _audit_files(best_path: Path, cand_path: Path, best_excluded: int | None = None, cand_excluded: int | None = None) -> dict:
    best = _load_per_case_means(best_path)
    cand = _load_per_case_means(cand_path)
    shared = sorted(set(best) & set(cand))
    missing_in_cand = sorted(set(best) - set(cand))
    missing_in_best = sorted(set(cand) - set(best))
    flipped_up, flipped_down = [], []
    unchanged = 0
    for cid in shared:
        d = round(cand[cid] - best[cid], 6)
        if d > 0:
            flipped_up.append({"id": cid, "before": best[cid], "after": cand[cid], "delta": d})
        elif d < 0:
            flipped_down.append({"id": cid, "before": best[cid], "after": cand[cid], "delta": d})
        else:
            unchanged += 1
    excluded_match = None
    if best_excluded is not None and cand_excluded is not None:
        excluded_match = int(best_excluded) == int(cand_excluded)
    denominator_ok = (not missing_in_cand) and (not missing_in_best) and (excluded_match is not False)
    return {
        "best_scored": len(best),
        "cand_scored": len(cand),
        "shared": len(shared),
        "excluded_match": excluded_match,
        "denominator_ok": denominator_ok,
        "flipped_up": flipped_up,
        "flipped_down": flipped_down,
        "unchanged": unchanged,
        "missing_in_cand": missing_in_cand,
        "missing_in_best": missing_in_best,
    }


def cmd_audit(args: argparse.Namespace) -> None:
    print(json.dumps(_audit_files(Path(args.best), Path(args.candidate), args.best_excluded, args.cand_excluded), indent=2))


def _iso_to_seconds(ts: str) -> float:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def _record_row(cfg_path: Path, row: dict) -> dict:
    cfg = json.loads(cfg_path.read_text())
    rows = cfg.setdefault("iteration_results", [])

    it = int(row.get("iteration", 0))
    # Idempotent by iteration number: replace an existing row for the same iteration on retry
    # (or regrade/promotion update) rather than appending duplicates that corrupt stop-check counts.
    replaced_idx = next((idx for idx, existing in enumerate(rows) if int(existing.get("iteration", -1)) == it), None)
    if replaced_idx is not None:
        rows[replaced_idx] = row
    else:
        rows.append(row)

    sm = cfg.get("split_mode")
    default_split = "all" if sm == "all_rows" else ("select" if sm == "three_way" else "test")
    cfg_goal_target = cfg["goal"].get("target") if isinstance(cfg.get("goal"), dict) else None

    # Recompute best pointers monotonically across rows so replacing an iteration never leaves stale best_*
    for r in rows:
        r_it = int(r.get("iteration", 0))
        r_dec = r.get("decision")
        if not ((r_dec == "baseline" and r_it == 0) or r_dec == "kept"):
            continue
        r_split = r.get("headline_split") or default_split
        score_block = r.get(r_split) or r.get("select") or r.get("test") or r.get("all") or {}
        objective_val = score_block.get("after") if isinstance(score_block, dict) else r.get("after_score")
        target = str(r.get("target") or cfg_goal_target or "score").lower()
        q_scores = r.get("quality_scores") if isinstance(r.get("quality_scores"), dict) else {}
        # Keep `best_score` as the quality score (for `no_change --best-score` carry-forward in
        # `auto_experiment_score`) and store `best_objective` for non-score targets.
        quality_val = q_scores.get(r_split, objective_val) if target != "score" else objective_val
        cfg["best_iteration"] = r_it
        cfg["best_sha"] = r.get("sha")
        cfg["best_score"] = quality_val
        cfg["best_objective"] = objective_val

    # Compute estimated_duration_time (seconds remaining) from real elapsed wall-clock timestamps
    durations = []
    for r in rows:
        if r.get("time_start") and r.get("time_end"):
            try:
                durations.append(max(0.0, _iso_to_seconds(r["time_end"]) - _iso_to_seconds(r["time_start"])))
            except ValueError:
                pass
    max_iters = int(cfg.get("max_iterations", 8))
    imp_done = sum(1 for r in rows if int(r.get("iteration", 0)) > 0 and r.get("basis") != "stall_triage")
    iters_left = max(0, max_iters - imp_done)
    eta_s = round((sum(durations) / len(durations)) * iters_left) if durations else None

    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n")
    return {
        "best_iteration": cfg.get("best_iteration"),
        "best_sha": cfg.get("best_sha"),
        "best_score": cfg.get("best_score"),
        "best_objective": cfg.get("best_objective"),
        "iterations_recorded": len(rows),
        "improvement_iterations_done": imp_done,
        "iterations_left": iters_left,
        "estimated_duration_time": eta_s,
    }


def cmd_record(args: argparse.Namespace) -> None:
    row = json.loads(Path(args.row_file).read_text()) if args.row_file else json.loads(args.row)
    print(json.dumps(_record_row(Path(args.config), row)))


def _stop_check_cfg(cfg: dict) -> dict:
    rows = cfg.get("iteration_results") or []
    max_iters = int(cfg.get("max_iterations", 8))

    imp_rows = [r for r in rows if int(r.get("iteration", 0)) > 0]
    imp_done = sum(1 for r in imp_rows if r.get("basis") != "stall_triage")
    iters_left = max(0, max_iters - imp_done)
    stall_triage_ran = any(r.get("basis") == "stall_triage" for r in imp_rows)

    discard_streak = 0
    no_change_streak = 0
    prompt_discard_streak = 0
    terminal_stall_stop = None
    for r in imp_rows:
        dec = r.get("decision")
        basis = r.get("basis")
        if basis == "stall_triage":
            dispatch = str(r.get("stall_dispatch") or "").strip().lower()
            if dispatch in ("artifact_gap", "structural", "grader_disagreement", "harness_infra"):
                discard_streak = 0
                prompt_discard_streak = 0
                terminal_stall_stop = None
            elif dispatch == "variance":
                terminal_stall_stop = "noise floor reached (stall: variance)"
            elif dispatch in ("out_of_scope", "structural_out_of_scope"):
                terminal_stall_stop = "lever out of files_to_optimize scope (stall: structural)"
            continue
        terminal_stall_stop = None
        if dec == "kept":
            discard_streak = 0
            no_change_streak = 0
            prompt_discard_streak = 0
        elif dec == "discarded":
            discard_streak += 1
            no_change_streak = 0
            if r.get("lever_layer") == "prompt":
                prompt_discard_streak += 1
            else:
                prompt_discard_streak = 0
        elif dec == "no_change":
            # Per SKILL.md Stop conditions: `no_change` iterations neither increment nor reset
            # discard streaks (three discards separated only by unscored `no_change` probes still
            # constitute a plateau of 3 consecutive *scored* discards).
            no_change_streak += 1

    scope = cfg.get("files_to_optimize") or []
    has_non_prompt_code = any(
        not str(f).lower().endswith((".md", ".txt", ".j2", ".jinja", ".jinja2"))
        for f in scope
    )

    if terminal_stall_stop:
        out = {"action": "stop", "stop_reason": terminal_stall_stop}
    elif imp_done >= max_iters:
        out = {"action": "stop", "stop_reason": "reached max_iterations"}
    elif no_change_streak >= 5:
        out = {"action": "stop", "stop_reason": "no_change streak (5 consecutive)"}
    elif discard_streak >= 3:
        if (not stall_triage_ran) and iters_left >= 2:
            out = {"action": "stall_triage", "stop_reason": None}
        else:
            out = {"action": "stop", "stop_reason": "plateau (3 consecutive discards)"}
    else:
        out = {"action": "continue", "stop_reason": None}

    out.update({
        "improvement_iterations_done": imp_done,
        "iterations_left": iters_left,
        "plateau_discard_streak": discard_streak,
        "prompt_discard_streak": prompt_discard_streak,
        "require_non_prompt_lever": prompt_discard_streak >= 2 and has_non_prompt_code,
        "no_change_streak": no_change_streak,
        "stall_triage_ran": stall_triage_ran,
    })
    return out


def cmd_stop_check(args: argparse.Namespace) -> None:
    cfg = json.loads(Path(args.config).read_text())
    print(json.dumps(_stop_check_cfg(cfg)))


def _submit_payload_dict(
    experiment_id: str,
    res: dict,
    iteration: int,
    sha: str,
    decision: str,
    time_start_ms: int,
    time_end_ms: int,
    goal_target: str = "score",
    goal_direction: str = "higher",
    split_mode: str = "val_test",
    best_score: float | None = None,
    reasoning: str | None = None,
    timestamp_ms: int | None = None,
    promoted: bool = False,
    regraded: bool = False,
    extra_tags: list[str] | None = None,
) -> dict:
    if not experiment_id:
        raise SystemExit("experiment_id is required")
    now_ms = int(timestamp_ms) if timestamp_ms is not None else int(time.time() * 1000)

    if decision == "no_change":
        if best_score is None:
            raise SystemExit("no_change requires --best-score (carried-forward marker, never 0)")
        score_value = float(best_score)
    else:
        sm = res.get("split_mode") or split_mode
        default_split = "all" if sm == "all_rows" else ("select" if sm == "three_way" else "test")
        split = res.get("headline_split") or default_split
        target = str(res.get("target") or goal_target or "score").lower()
        q_scores = res.get("quality_scores") if isinstance(res.get("quality_scores"), dict) else {}
        if target != "score":
            if split not in q_scores:
                raise SystemExit(
                    f"non-score target {target!r} requires result.quality_scores[{split!r}] so "
                    "auto_experiment_score reports quality rather than dollars/seconds"
                )
            score_value = float(q_scores[split])
        else:
            tblock = res[split] if split in res else res.get("select") or res.get("test") or res.get("all") or {}
            score_value = float(tblock["after"])

    extra = [t for t in (extra_tags or []) if t]
    if promoted:
        res = {**res, "basis": "promoted"}
        extra.append("promoted:higher_power_confirmation")
    if regraded:
        res = {**res, "basis": "regraded"}

    tags = _build_tags_list(
        res, iteration, sha, decision,
        int(time_start_ms), int(time_end_ms),
        goal_target, goal_direction, split_mode,
        extra_tags=extra,
    )
    final_reasoning = reasoning or res.get("reasoning") or ""
    if not final_reasoning:
        raise SystemExit("reasoning is required for LLM-Obs metric submission")

    metric = {
        "label": "auto_experiment_score",
        "metric_type": "score",
        "score_value": score_value,
        "reasoning": final_reasoning,
        "timestamp_ms": now_ms,
        "tags": tags,
    }
    return {"experiment_id": experiment_id, "metrics": [metric]}


def cmd_submit_payload(args: argparse.Namespace) -> None:
    res = json.loads(Path(args.result).read_text()) if args.result else {"basis": args.basis or args.decision}
    payload = _submit_payload_dict(
        experiment_id=args.experiment_id,
        res=res,
        iteration=int(args.iteration),
        sha=args.sha,
        decision=args.decision,
        time_start_ms=int(args.time_start_ms),
        time_end_ms=int(args.time_end_ms),
        goal_target=args.goal_target,
        goal_direction=args.goal_direction,
        split_mode=args.split_mode,
        best_score=args.best_score,
        reasoning=args.reasoning,
        timestamp_ms=args.timestamp_ms,
        promoted=args.promoted,
        regraded=args.regraded,
        extra_tags=args.extra_tag,
    )
    print(json.dumps(payload, indent=2))


def cmd_case_payloads(args: argparse.Namespace) -> None:
    rows = _read_jsonl(Path(args.results_jsonl))
    if not rows:
        raise SystemExit(f"no scored rows in {args.results_jsonl}")
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        grouped.setdefault(str(r["id"]), []).append(r)

    now_ms = int(args.timestamp_ms) if args.timestamp_ms is not None else int(time.time() * 1000)
    metrics = []
    for cid in sorted(grouped):
        case_rows = grouped[cid]
        score_mean = round(sum(float(r["score"]) for r in case_rows) / len(case_rows), 6)
        last = case_rows[-1]
        tags = [
            f"iteration:{int(args.iteration)}",
            f"split:{args.split.lower()}",
            f"case_id:{cid.lower()}",
            f"git.commit.sha:{args.sha.lower()}",
            f"grader_version:{int(args.grader_version)}",
        ]
        if last.get("trace_id"):
            tags.append(f"trace_id:{str(last['trace_id']).lower()}")
        if last.get("span_id"):
            tags.append(f"case_span_id:{str(last['span_id']).lower()}")
        metrics.append({
            "label": "auto_experiment_case_score",
            "metric_type": "score",
            "score_value": score_mean,
            "reasoning": str(last.get("justification") or "")[:1000],
            "timestamp_ms": now_ms,
            "tags": tags,
        })

    batch_size = max(1, int(args.batch_size))
    batches = [
        {"experiment_id": args.experiment_id, "metrics": metrics[i : i + batch_size]}
        for i in range(0, len(metrics), batch_size)
    ]
    over_cap = args.total_planned_events is not None and int(args.total_planned_events) > 2000
    print(json.dumps({
        "total_cases": len(metrics),
        "batch_count": len(batches),
        "over_2000_cap": over_cap,
        "batches": batches,
    }, indent=2))


def _render_narrative_file(cfg: dict, out_path: Path, summary: str | None = None) -> str:
    rows = cfg.get("iteration_results") or []
    split_mode = cfg.get("split_mode")
    all_rows = split_mode == "all_rows"
    three_way = split_mode == "three_way"
    primary_col = "select" if three_way else "test"

    if all_rows:
        lines = [
            "| iter | layer | change (one line) | in-sample | Δ | n_moved | basis | $/case | p50 s | scored/excl/err | sha |",
            "|------|-------|-------------------|-----------|---|---------|-------|--------|-------|-----------------|-----|",
        ]
    else:
        lines = [
            f"| iter | layer | change (one line) | {primary_col} | val | Δ{primary_col} | n_moved | basis | $/case | p50 s | scored/excl/err | sha |",
            "|------|-------|-------------------|--------|-----|--------|---------|-------|--------|-------|-----------------|-----|",
        ]

    base_cost = None
    base_p95 = None
    for row in rows:
        it = row.get("iteration", 0)
        layer = str(row.get("lever_layer") or "—")
        change = str(row.get("change") or ("baseline" if it == 0 else "")).replace("\r", " ").replace("\n", " ").replace("|", "/")[:60]
        basis = row.get("basis") or row.get("decision") or "—"
        sha = str(row.get("sha") or "")[:7] or "—"
        usage = row.get("usage") or {}
        cost = usage.get("cost_usd_mean")
        p50 = row.get("latency_p50")
        p95 = usage.get("latency_ms_p95")
        if it == 0:
            base_cost = cost
            base_p95 = p95
        warn = ""
        if it > 0 and row.get("decision") == "kept":
            if isinstance(cost, (int, float)) and isinstance(base_cost, (int, float)) and base_cost > 0 and cost > 1.2 * base_cost:
                warn += " [cost>+20%]"
            if isinstance(p95, (int, float)) and isinstance(base_p95, (int, float)) and base_p95 > 0 and p95 > 1.2 * base_p95:
                warn += " [p95>+20%]"
        cost_s = f"{cost:.4f}" if isinstance(cost, (int, float)) else "—"
        p50_s = f"{p50:.2f}" if isinstance(p50, (int, float)) else "—"
        hs = row.get("headline_split")
        t = (row.get(hs) if hs else None) or row.get("select") or row.get("test") or row.get("all") or {}
        v = row.get("val") or {}
        counts = f"{t.get('scored', '—')}/{t.get('excluded', '—')}/{t.get('errored', '—')}"
        delta = t.get("delta")
        delta_s = "—" if it == 0 or delta is None else (f"**{delta:+.4f}**" if row.get("significant") else f"{delta:+.4f}")
        n_moved = "—" if it == 0 else str(row.get("n_moved", "—"))
        if all_rows:
            score_s = f"{t['after']:.4f}" if isinstance(t.get("after"), (int, float)) else "—"
            lines.append(f"| {it} | {layer} | {change}{warn} | {score_s} | {delta_s} | {n_moved} | {basis} | {cost_s} | {p50_s} | {counts} | {sha} |")
        else:
            ts = f"{t['after']:.4f}" if isinstance(t.get("after"), (int, float)) else "—"
            vs = f"{v['after']:.4f}" if isinstance(v.get("after"), (int, float)) else "—"
            lines.append(f"| {it} | {layer} | {change}{warn} | {ts} | {vs} | {delta_s} | {n_moved} | {basis} | {cost_s} | {p50_s} | {counts} | {sha} |")

    content = "\n".join(lines) + "\n\n" + (summary or "_Summary pending._") + "\n"
    out_path.write_text(content)
    return str(out_path)


def cmd_render_narrative(args: argparse.Namespace) -> None:
    cfg = json.loads(Path(args.config).read_text())
    written = _render_narrative_file(cfg, Path(args.out), args.summary)
    print(f"wrote {written}")


def cmd_init_baseline(args: argparse.Namespace) -> None:
    """Single-call composite Step 2.4-2.6: verify-mean -> signals -> calibrate -> climbability -> Iter-0 record -> narrative -> payload."""
    cfg_path = Path(args.config)
    cfg = json.loads(cfg_path.read_text())
    cfg_dir = cfg_path.parent

    goal_cfg = cfg.get("goal") if isinstance(cfg.get("goal"), dict) else {}
    split_mode = args.split_mode or cfg.get("split_mode") or "val_test"
    target = args.target or goal_cfg.get("target") or "score"
    direction = args.direction or goal_cfg.get("direction") or ("lower" if target in ("cost_usd", "latency_s") else "higher")
    max_runs = int(args.max_runs if args.max_runs is not None else cfg.get("max_runs", 5))
    min_ship = float(args.min_shippable_delta if args.min_shippable_delta is not None else cfg.get("min_shippable_delta", 0.05))
    flip = float(args.judge_flip_rate if args.judge_flip_rate is not None else (cfg.get("judge_flip_rate") or 0.0))
    exp_id = args.experiment_id or cfg.get("dd_auto_experiment_id")
    sha = args.sha or cfg.get("start_sha") or ""

    headline_key = "all" if split_mode == "all_rows" else ("select" if split_mode == "three_way" else "test")
    h_stdout_path = args.all_stdout if split_mode == "all_rows" else (args.select_stdout if split_mode == "three_way" else args.test_stdout)
    if not h_stdout_path:
        raise SystemExit(f"init-baseline (--split-mode {split_mode}) requires --{headline_key}-stdout")
    h_obj = json.loads(Path(h_stdout_path).read_text())
    v_obj = json.loads(Path(args.val_stdout).read_text()) if (split_mode != "all_rows" and args.val_stdout) else None
    if split_mode != "all_rows" and v_obj is None:
        raise SystemExit(f"init-baseline (--split-mode {split_mode}) requires --val-stdout")

    # 1. Verify raw-row means to 1e-9 before mutating config.json (both quality score and configured target).
    # Require the raw JSONL files (explicit --<split>-jsonl or canonical path under config.json's directory).
    default_jsonls = {
        "val": cfg_dir / "eval_results.val.jsonl",
        "select": cfg_dir / "holdout" / "eval_results.select.jsonl",
        "test": cfg_dir / "holdout" / "eval_results.test.jsonl",
        "all": cfg_dir / "eval_results.all.jsonl",
    }
    cfg_prices = cfg.get("prices") if isinstance(cfg.get("prices"), dict) else None
    verify_checks: dict[str, dict] = {}
    init_verify_pairs: list[tuple[str, Path, dict]] = []
    if split_mode != "all_rows":
        val_jpath = Path(args.val_jsonl) if args.val_jsonl else default_jsonls["val"]
        if not val_jpath.exists():
            raise SystemExit(
                f"init-baseline requires raw rows for val to verify mean to 1e-9: "
                f"pass --val-jsonl or ensure {val_jpath} exists"
            )
        init_verify_pairs.append(("val", val_jpath, v_obj))
    h_jsonl_arg = args.all_jsonl if split_mode == "all_rows" else (args.select_jsonl if split_mode == "three_way" else args.test_jsonl)
    h_jpath = Path(h_jsonl_arg) if h_jsonl_arg else default_jsonls[headline_key]
    if not h_jpath.exists():
        raise SystemExit(
            f"init-baseline requires raw rows for {headline_key} to verify mean to 1e-9: "
            f"pass --{headline_key}-jsonl or ensure {h_jpath} exists"
        )
    init_verify_pairs.append((headline_key, h_jpath, h_obj))
    for sname, jpath, sobj in init_verify_pairs:
        vm_s = _verify_mean_check(jpath, float(sobj["mean"]), target="score")
        verify_checks[sname] = vm_s
        if not vm_s["ok"]:
            print(json.dumps({"ok": False, "stage": "verify_mean", "split": sname, "verify_mean": vm_s}, indent=2), file=sys.stderr)
            raise SystemExit(1)
        if target != "score":
            t_mean = _extract_target_stats(sobj, target, f"{sname}_stdout")["mean"]
            vm_t = _verify_mean_check(jpath, float(t_mean), target=target, prices=cfg_prices)
            verify_checks[f"{sname}_{target}"] = vm_t
            if not vm_t["ok"]:
                print(json.dumps({"ok": False, "stage": "verify_mean", "split": sname, "target": target, "verify_mean": vm_t}, indent=2), file=sys.stderr)
                raise SystemExit(1)

    # 2. Execution signal contrast on val (or all)
    sig_jpath = init_verify_pairs[0][1]
    signals_out = _summarize_signals_data(sig_jpath)

    # 3. Calibrate runs, min_delta, and per-guardrail floors for goal.hold[]
    h_t = _extract_target_stats(h_obj, target, f"{headline_key}_stdout")
    v_t = _extract_target_stats(v_obj, target, "val_stdout") if v_obj is not None else h_t
    hold_metrics = list(goal_cfg.get("hold") or [])
    guardrails_in = json.loads(args.guardrails_json) if args.guardrails_json else {}
    for hm in hold_metrics:
        if hm not in guardrails_in:
            hm_stats = _extract_target_stats(h_obj, hm, f"{headline_key}_stdout[{hm}]")
            guardrails_in[hm] = {"baseline": hm_stats["mean"], "stdev": hm_stats["stdev"]}

    cal = _calibrate_data(
        val_stdev=v_t["stdev"],
        test_stdev=h_t["stdev"],
        max_runs=max_runs,
        target=target,
        baseline=h_t["mean"],
        judge_flip_rate=flip,
        guardrails_in=guardrails_in,
    )

    # If pilot ran fewer runs than derived `runs`, pause so caller re-runs baselines at derived runs
    actual_runs = min(int(h_t["runs"]), int(v_t["runs"]))
    if cal["runs"] > actual_runs and not args.force_record:
        print(json.dumps({
            "status": "needs_rerun_at_derived_runs",
            "pilot_runs": actual_runs,
            "derived_runs": cal["runs"],
            "verify_mean": verify_checks,
            "signals": signals_out,
            "calibration": cal,
        }, indent=2))
        return

    # 4. Gate 3 climbability check
    climb = _check_climbability_data(
        test_obj=h_obj,
        min_shippable_delta=min_ship,
        val_obj=v_obj,
        target=target,
        direction=direction,
        split_mode=split_mode,
        reachable_ceiling=args.reachable_ceiling,
    )

    # 5. Build iteration-0 result.json & update config.json calibration + preflight fields
    h_score = _extract_target_stats(h_obj, "score", f"{headline_key}_stdout")
    v_score = _extract_target_stats(v_obj, "score", "val_stdout") if v_obj is not None else None
    q_scores = {headline_key: h_score["mean"]}
    if v_score is not None:
        q_scores["val"] = v_score["mean"]

    time_start = args.time_start or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    time_end = args.time_end or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    time_start_ms = int(round(_iso_to_seconds(time_start) * 1000))
    time_end_ms = int(round(_iso_to_seconds(time_end) * 1000))

    reasoning = args.reasoning or (
        f"BASELINE — {headline_key} {target}={h_t['mean']:.4f} (stdev={h_t['stdev']:.4f}, runs={h_t['runs']}, "
        f"scored={h_obj['scored']}, excluded={h_obj['excluded']}, errored={h_obj['errored']}); "
        f"preflight={climb['preflight']}."
    )

    res: dict = {
        "headline_split": headline_key,
        "split_mode": split_mode,
        "target": target,
        "grader_version": h_obj.get("grader_version", cfg.get("grader_version", 1)),
        "runs": h_t["runs"],
        "min_delta": cal["min_delta"],
        "quality_scores": q_scores,
        headline_key: {
            "dataset_id": h_obj.get("dataset_id"),
            "before": h_t["mean"],
            "after": h_t["mean"],
            "stdev": h_t["stdev"],
            "delta": 0.0,
            "se_diff": 0.0,
            "t_stat": None,
            "scored": h_obj["scored"],
            "excluded": h_obj["excluded"],
            "errored": h_obj["errored"],
            "truncated": h_obj["truncated"],
        },
        "overfit_gap": None,
        "guardrails": [],
        "usage": h_obj.get("usage", {}),
        "latency_p50": h_obj.get("latency_p50"),
        "latency_p95": h_obj.get("latency_p95"),
        "score_distribution": compute_distribution(h_score["per_case_means"], f"case_means_{headline_key}"),
        "decision": "baseline",
        "significant": False,
        "is_best": True,
        "basis": "baseline",
        "suspicious": None,
        "suspicion_checked": False,
        "lever_layer": None,
        "n_moved": 0,
        "reasoning": reasoning,
    }
    if v_obj is not None:
        res["val"] = {
            "dataset_id": v_obj.get("dataset_id"),
            "before": v_t["mean"],
            "after": v_t["mean"],
            "stdev": v_t["stdev"],
            "delta": 0.0,
            "se_diff": 0.0,
            "t_stat": None,
            "scored": v_obj["scored"],
            "excluded": v_obj["excluded"],
            "errored": v_obj["errored"],
            "truncated": v_obj["truncated"],
        }

    cfg["runs"] = cal["runs"]
    cfg["min_delta"] = cal["min_delta"]
    cfg["guardrail_floors"] = cal["guardrail_floors"]
    cfg["judge_flip_rate"] = cal["judge_flip_rate"]
    cfg["noise_floor_test"] = climb["noise_floor_test"]
    cfg["saturation_class"] = climb["saturation_class"]
    cfg["preflight"] = climb["preflight"]
    cfg["resolution_note"] = cal["resolution_note"]
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n")

    result_path = Path(args.result_out) if args.result_out else (cfg_dir / "result.json")
    result_path.write_text(json.dumps(res, indent=2) + "\n")

    row = {
        **res,
        "iteration": 0,
        "sha": sha,
        "change": "baseline",
        "time_start": time_start,
        "time_end": time_end,
    }
    rec_out = _record_row(cfg_path, row)

    updated_cfg = json.loads(cfg_path.read_text())
    narr_path = Path(args.narrative_out) if args.narrative_out else (cfg_dir / "narrative.md")
    _render_narrative_file(updated_cfg, narr_path, args.narrative_summary or f"Baseline established ({climb['preflight']}).")

    submit_payload = None
    if exp_id:
        submit_payload = _submit_payload_dict(
            experiment_id=exp_id,
            res=res,
            iteration=0,
            sha=sha,
            decision="baseline",
            time_start_ms=time_start_ms,
            time_end_ms=time_end_ms,
            goal_target=target,
            goal_direction=direction,
            split_mode=split_mode,
            reasoning=reasoning,
        )
        if args.payload_out:
            Path(args.payload_out).write_text(json.dumps(submit_payload, indent=2) + "\n")

    print(json.dumps({
        "status": "stop" if climb["preflight"].startswith("STOP:") else "recorded",
        "verify_mean": verify_checks,
        "signals": signals_out,
        "calibration": cal,
        "climbability": climb,
        "result_path": str(result_path),
        "narrative_path": str(narr_path),
        "result": res,
        "record": rec_out,
        "submit_payload": submit_payload,
    }, indent=2))


def cmd_finish_iteration(args: argparse.Namespace) -> None:
    """Single-call composite Step 4: verify-mean -> audit -> decide -> result.json -> record -> narrative -> submit-payload -> stop-check."""
    cfg_path = Path(args.config)
    cfg = json.loads(cfg_path.read_text())
    cfg_dir = cfg_path.parent

    goal_cfg = cfg.get("goal") if isinstance(cfg.get("goal"), dict) else {}
    split_mode = args.split_mode or cfg.get("split_mode") or "val_test"
    target = args.target or goal_cfg.get("target") or "score"
    direction = args.direction or goal_cfg.get("direction") or ("lower" if target in ("cost_usd", "latency_s") else "higher")
    min_delta = args.min_delta if args.min_delta is not None else cfg.get("min_delta")
    if min_delta is None:
        raise SystemExit("finish-iteration requires --min-delta or config.json.min_delta")
    exp_id = args.experiment_id or cfg.get("dd_auto_experiment_id")

    hold_floors_json = args.hold_floors_json
    if hold_floors_json is None and isinstance(cfg.get("guardrail_floors"), dict) and cfg["guardrail_floors"]:
        hold_floors_json = json.dumps(cfg["guardrail_floors"])

    # 1. Verify raw-row means to 1e-9 on EVERY evaluated split before mutating any state.
    # Explicit --cand-<split>-jsonl takes precedence; otherwise fall back to the canonical path
    # under config.json's directory. Missing raw JSONL files hard-fail rather than skipping verification.
    default_jsonls = {
        "val": cfg_dir / "eval_results.val.jsonl",
        "select": cfg_dir / "holdout" / "eval_results.select.jsonl",
        "test": cfg_dir / "holdout" / "eval_results.test.jsonl",
        "all": cfg_dir / "eval_results.all.jsonl",
    }
    verify_checks: dict[str, dict] = {}
    verify_pairs: list[tuple[str, str | None, str | None]] = []
    if split_mode == "all_rows":
        verify_pairs.append(("all", args.cand_all_jsonl or args.cand_headline_jsonl, args.cand_all))
    else:
        verify_pairs.append(("val", args.cand_val_jsonl, args.cand_val))
        h_name = "select" if split_mode == "three_way" else "test"
        h_jsonl = args.cand_select_jsonl if split_mode == "three_way" else args.cand_test_jsonl
        h_std = args.cand_select if split_mode == "three_way" else args.cand_test
        verify_pairs.append((h_name, h_jsonl or args.cand_headline_jsonl, h_std))
    cfg_prices = cfg.get("prices") if isinstance(cfg.get("prices"), dict) else None
    for sname, jpath_arg, spath in verify_pairs:
        if not spath:
            raise SystemExit(f"finish-iteration (--split-mode {split_mode}) requires --cand-{sname}")
        jpath = Path(jpath_arg) if jpath_arg else default_jsonls[sname]
        if not jpath.exists():
            raise SystemExit(
                f"finish-iteration requires raw candidate rows for {sname} to verify mean to 1e-9: "
                f"pass --cand-{sname}-jsonl or ensure {jpath} exists"
            )
        sobj = json.loads(Path(spath).read_text())
        vm = _verify_mean_check(jpath, float(sobj["mean"]), target="score")
        verify_checks[sname] = vm
        if not vm["ok"]:
            print(json.dumps({"ok": False, "stage": "verify_mean", "split": sname, "verify_mean": vm}, indent=2), file=sys.stderr)
            raise SystemExit(1)
        if target != "score":
            t_mean = _extract_target_stats(sobj, target, f"cand_{sname}")["mean"]
            vm_t = _verify_mean_check(jpath, float(t_mean), target=target, prices=cfg_prices)
            verify_checks[f"{sname}_{target}"] = vm_t
            if not vm_t["ok"]:
                print(json.dumps({"ok": False, "stage": "verify_mean", "split": sname, "target": target, "verify_mean": vm_t}, indent=2), file=sys.stderr)
                raise SystemExit(1)

    # 2. ID-keyed audit diff on val (or all in all_rows mode)
    if split_mode == "all_rows":
        if not (args.best_all and args.cand_all):
            raise SystemExit("finish-iteration (--split-mode all_rows) requires --best-all and --cand-all")
        b_aud, c_aud = json.loads(Path(args.best_all).read_text()), json.loads(Path(args.cand_all).read_text())
        audit_out = _audit_files(Path(args.best_all), Path(args.cand_all), b_aud.get("excluded"), c_aud.get("excluded"))
    else:
        if not (args.best_val and args.cand_val):
            raise SystemExit(f"finish-iteration (--split-mode {split_mode}) requires --best-val and --cand-val")
        b_aud, c_aud = json.loads(Path(args.best_val).read_text()), json.loads(Path(args.cand_val).read_text())
        audit_out = _audit_files(Path(args.best_val), Path(args.cand_val), b_aud.get("excluded"), c_aud.get("excluded"))

    # 3. Run decide
    dec_ns = argparse.Namespace(
        split_mode=split_mode,
        best_val=args.best_val,
        cand_val=args.cand_val,
        best_select=args.best_select,
        cand_select=args.cand_select,
        best_test=args.best_test,
        cand_test=args.cand_test,
        best_all=args.best_all,
        cand_all=args.cand_all,
        min_delta=min_delta,
        target=target,
        direction=direction,
        target_ceiling=args.target_ceiling,
        guardrails_json=args.guardrails_json,
        hold_floors_json=hold_floors_json,
        memorization_verdict=args.memorization_verdict,
        lever_layer=args.lever_layer,
    )
    res = _decide_dict(dec_ns)

    # Guard suspicion check mechanically: pause before committing a suspicious jump unless checked
    if res.get("suspicious") and not args.suspicion_checked:
        print(json.dumps({
            "status": "needs_suspicion_check",
            "suspicious": res["suspicious"],
            "verify_mean": verify_checks,
            "audit": audit_out,
            "result": res,
        }, indent=2))
        return

    res["suspicion_checked"] = bool(args.suspicion_checked)
    if args.change_class:
        res["change_class"] = args.change_class

    time_start = args.time_start
    time_end = args.time_end or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    time_start_ms = int(round(_iso_to_seconds(time_start) * 1000))
    time_end_ms = int(round(_iso_to_seconds(time_end) * 1000))

    h_split = res["headline_split"]
    h_blk = res.get(h_split) or {}
    boot = h_blk.get("bootstrap") or {}
    ci = boot.get("ci_95")
    ci_s = f"[{ci[0]}, {ci[1]}]" if ci else "N/A"
    auto_lead = (
        f"{res['decision'].upper()} — {res['basis']} on {h_split} "
        f"(Δvs_best {h_blk.get('delta', 0.0):+.4f}, bootstrap CI {ci_s}, "
        f"n_moved={res.get('n_moved', 0)}/{h_blk.get('scored', 0)}, t={h_blk.get('t_stat')})."
    )
    reasoning = args.reasoning or f"{auto_lead} {args.change}."
    res["reasoning"] = reasoning

    if args.dry_run:
        print(json.dumps({
            "status": "dry_run",
            "verify_mean": verify_checks,
            "audit": audit_out,
            "result": res,
        }, indent=2))
        return

    # 4. Write result.json
    result_path = Path(args.result_out) if args.result_out else (cfg_dir / "result.json")
    result_path.write_text(json.dumps(res, indent=2) + "\n")

    # 5. Record into config.json (advances best pointers & computes ETA)
    row = {
        **res,
        "iteration": int(args.iteration),
        "sha": args.sha,
        "change": args.change,
        "time_start": time_start,
        "time_end": time_end,
    }
    rec_out = _record_row(cfg_path, row)

    # 6. Render narrative.md
    updated_cfg = json.loads(cfg_path.read_text())
    narr_path = Path(args.narrative_out) if args.narrative_out else (cfg_dir / "narrative.md")
    _render_narrative_file(updated_cfg, narr_path, args.narrative_summary)

    # 7. Build submit_payload (when experiment_id is available)
    submit_payload = None
    if exp_id:
        submit_payload = _submit_payload_dict(
            experiment_id=exp_id,
            res=res,
            iteration=int(args.iteration),
            sha=args.sha,
            decision=res["decision"],
            time_start_ms=time_start_ms,
            time_end_ms=time_end_ms,
            goal_target=target,
            goal_direction=direction,
            split_mode=split_mode,
            best_score=updated_cfg.get("best_score"),
            reasoning=reasoning,
        )
        if args.payload_out:
            Path(args.payload_out).write_text(json.dumps(submit_payload, indent=2) + "\n")

    # 8. Evaluate stop-check state machine
    stop_out = _stop_check_cfg(updated_cfg)

    print(json.dumps({
        "status": "recorded",
        "verify_mean": verify_checks,
        "audit": audit_out,
        "result_path": str(result_path),
        "narrative_path": str(narr_path),
        "result": res,
        "record": rec_out,
        "submit_payload": submit_payload,
        "stop_check": stop_out,
    }, indent=2))


def cmd_verify_final(args: argparse.Namespace) -> None:
    cfg = json.loads(Path(args.config).read_text())
    fr = cfg.get("final_result") or {}
    errors: list[str] = []

    for key in ("merge_recommendation", "selection_rounds", "noise_calibration", "reasoning"):
        if fr.get(key) in (None, "", {}):
            errors.append(f"final_result.{key} is missing")

    def _check_case_count(blk: dict, expected_n: object, label: str) -> None:
        actual = blk.get("case_count")
        if isinstance(actual, bool) or not isinstance(actual, int) or actual <= 0:
            errors.append(f"{label}.case_count ({actual}) must be a positive integer")
            return
        if isinstance(expected_n, int) and not isinstance(expected_n, bool) and actual > expected_n:
            errors.append(f"{label}.case_count ({actual}) exceeds expected split size ({expected_n})")
        split_n = blk.get("split_case_count")
        if isinstance(expected_n, int) and not isinstance(expected_n, bool) and split_n is not None and (isinstance(split_n, bool) or split_n != expected_n):
            errors.append(f"{label}.split_case_count ({split_n}) != expected ({expected_n})")

    if cfg.get("split_mode") == "all_rows":
        all_blk = fr.get("all") or {}
        if not all_blk:
            errors.append("final_result.all is missing for split_mode=all_rows")
        else:
            expected_n = cfg.get("val_case_count") or cfg.get("case_count")
            _check_case_count(all_blk, expected_n, "final_result.all")
            for sub in ("baseline_score", "best_score", "delta", "n_moved"):
                if all_blk.get(sub) is None:
                    errors.append(f"final_result.all.{sub} is missing")
    else:
        test = fr.get("test") or {}
        val = fr.get("val") or {}
        if not val:
            errors.append("final_result.val is missing")
        else:
            if cfg.get("val_dataset_id") and val.get("dataset_id") != cfg["val_dataset_id"]:
                errors.append(f"final_result.val.dataset_id ({val.get('dataset_id')}) != config.val_dataset_id ({cfg['val_dataset_id']})")
            _check_case_count(val, cfg.get("val_case_count"), "final_result.val")
            for sub in ("baseline_score", "best_score", "delta"):
                if val.get(sub) is None:
                    errors.append(f"final_result.val.{sub} is missing")
        if not test:
            errors.append("final_result.test is missing")
        else:
            if test.get("dataset_id") and val.get("dataset_id") and test["dataset_id"] == val["dataset_id"]:
                errors.append("final_result.test.dataset_id equals final_result.val.dataset_id")
            if cfg.get("select_dataset_id") and test.get("dataset_id") == cfg["select_dataset_id"]:
                errors.append("final_result.test.dataset_id equals config.select_dataset_id")
            if cfg.get("test_dataset_id") and test.get("dataset_id") != cfg["test_dataset_id"]:
                errors.append(f"final_result.test.dataset_id ({test.get('dataset_id')}) != config.test_dataset_id ({cfg['test_dataset_id']})")
            _check_case_count(test, cfg.get("test_case_count"), "final_result.test")
            for sub in ("baseline_score", "best_score", "delta", "n_moved", "pooled_runs_per_side"):
                if test.get(sub) is None:
                    errors.append(f"final_result.test.{sub} is missing")

    if errors:
        print(json.dumps({"ok": False, "errors": errors}, indent=2), file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps({"ok": True, "errors": []}))


def main() -> None:
    p = argparse.ArgumentParser(description="Deterministic helper for auto-experiment")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("split")
    sp.add_argument("--input", required=True)
    sp.add_argument("--val-out")
    sp.add_argument("--select-out")
    sp.add_argument("--test-out")
    sp.add_argument("--all-out")
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--stratify-by")
    sp.add_argument("--ratio", type=float, default=None, help="val fraction (defaults: 0.7 for 2-way, 0.5 for 3-way)")
    sp.add_argument("--select-ratio", type=float, default=0.25)
    sp.add_argument("--three-way", action="store_true")
    sp.add_argument("--force-split", action="store_true")
    sp.set_defaults(func=cmd_split)

    ac = sub.add_parser("audit-corpus")
    ac.add_argument("--splits", nargs="+", required=True, help="name=path pairs, e.g. val=v.jsonl test=t.jsonl")
    ac.set_defaults(func=cmd_audit_corpus)

    ss = sub.add_parser("summarize-signals")
    ss.add_argument("--results-jsonl", required=True)
    ss.add_argument("--pass-threshold", type=float, default=1.0)
    ss.set_defaults(func=cmd_summarize_signals)

    vm = sub.add_parser("verify-mean")
    vm.add_argument("--results-jsonl", required=True)
    vm.add_argument("--printed-mean", type=float, required=True)
    vm.add_argument("--target", choices=("score", "cost_usd", "latency_s"), default="score")
    vm.add_argument("--config")
    vm.add_argument("--prices-json")
    vm.set_defaults(func=cmd_verify_mean)

    cc = sub.add_parser("check-climbability")
    cc.add_argument("--test-stdout", required=True)
    cc.add_argument("--val-stdout")
    cc.add_argument("--min-shippable-delta", type=float, required=True)
    cc.add_argument("--reachable-ceiling", type=float, help="optional census-implied reachable ceiling (hard-STOPs if noise_floor exceeds it)")
    cc.add_argument("--target", choices=("score", "cost_usd", "latency_s"), default="score")
    cc.add_argument("--direction", choices=("higher", "lower"), default="higher")
    cc.add_argument("--split-mode", choices=("val_test", "three_way", "all_rows"), default="val_test")
    cc.set_defaults(func=cmd_check_climbability)

    cal = sub.add_parser("calibrate")
    cal.add_argument("--val-stdev", type=float, required=True)
    cal.add_argument("--test-stdev", type=float, required=True)
    cal.add_argument("--max-runs", type=int, required=True)
    cal.add_argument("--target", choices=("score", "cost_usd", "latency_s"), default="score")
    cal.add_argument("--baseline", type=float, help="baseline mean of target (required for cost_usd/latency_s)")
    cal.add_argument("--judge-flip-rate", type=float, default=0.0)
    cal.add_argument("--guardrails-json")
    cal.set_defaults(func=cmd_calibrate)

    mem = sub.add_parser("check-memorization")
    mem.add_argument("--diff-file", required=True)
    mem.add_argument("--val-cache", required=True)
    mem.set_defaults(func=cmd_check_memorization)

    dist = sub.add_parser("distribution")
    dist.add_argument("--per-case-json", required=True)
    dist.add_argument("--basis", default="case_means_test")
    dist.set_defaults(func=cmd_distribution)

    dec = sub.add_parser("decide")
    dec.add_argument("--split-mode", choices=("val_test", "three_way", "all_rows"), default="val_test")
    dec.add_argument("--best-val")
    dec.add_argument("--cand-val")
    dec.add_argument("--best-select")
    dec.add_argument("--cand-select")
    dec.add_argument("--best-test")
    dec.add_argument("--cand-test")
    dec.add_argument("--best-all")
    dec.add_argument("--cand-all")
    dec.add_argument("--min-delta", type=float, required=True)
    dec.add_argument("--target", choices=("score", "cost_usd", "latency_s"), default="score")
    dec.add_argument("--direction", choices=("higher", "lower"), default="higher")
    dec.add_argument("--target-ceiling", type=float)
    dec.add_argument("--guardrails-json")
    dec.add_argument("--hold-floors-json", help="JSON dict of {metric: min_delta} to evaluate guardrails from metric_stats")
    dec.add_argument("--memorization-verdict", choices=("clean", "explained", "memorized"), default="clean")
    dec.add_argument(
        "--lever-layer",
        choices=("retrieval", "tool_io", "preprocessing", "control_flow", "postprocessing", "model_params", "prompt", "code_and_prompt"),
    )
    dec.set_defaults(func=cmd_decide)

    pc = sub.add_parser("pool-confirm")
    pc.add_argument("--baseline-results", nargs="+", required=True)
    pc.add_argument("--best-results", nargs="+", required=True)
    pc.add_argument("--min-delta", type=float, required=True)
    pc.add_argument("--target", choices=("score", "cost_usd", "latency_s"), default="score")
    pc.add_argument("--direction", choices=("higher", "lower"), default="higher")
    pc.add_argument("--config", help="optional config.json path to load prices when --prices-json is omitted (defaults to adjacent config.json)")
    pc.add_argument("--prices-json")
    pc.add_argument("--hold-score-min-delta", type=float)
    pc.add_argument("--hold-floors-json", help="JSON dict of {metric: min_delta} held guardrails across pooled files")
    pc.add_argument("--dataset-id")
    pc.set_defaults(func=cmd_pool_confirm)

    aud = sub.add_parser("audit")
    aud.add_argument("--best", required=True)
    aud.add_argument("--candidate", required=True)
    aud.add_argument("--best-excluded", type=int)
    aud.add_argument("--cand-excluded", type=int)
    aud.set_defaults(func=cmd_audit)

    rec = sub.add_parser("record")
    rec.add_argument("--config", required=True)
    rec_src = rec.add_mutually_exclusive_group(required=True)
    rec_src.add_argument("--row")
    rec_src.add_argument("--row-file")
    rec.set_defaults(func=cmd_record)

    sc = sub.add_parser("stop-check")
    sc.add_argument("--config", required=True)
    sc.set_defaults(func=cmd_stop_check)

    bt = sub.add_parser("build-tags")
    bt.add_argument("--result", required=True)
    bt.add_argument("--iteration", type=int, required=True)
    bt.add_argument("--sha", required=True)
    bt.add_argument("--decision", required=True)
    bt.add_argument("--time-start-ms", type=int, required=True)
    bt.add_argument("--time-end-ms", type=int, required=True)
    bt.add_argument("--goal-target", default="score")
    bt.add_argument("--goal-direction", default="higher")
    bt.add_argument("--split-mode", default="val_test")
    bt.set_defaults(func=cmd_build_tags)

    spay = sub.add_parser("submit-payload")
    spay.add_argument("--experiment-id", required=True)
    spay.add_argument("--result")
    spay.add_argument("--iteration", type=int, required=True)
    spay.add_argument("--sha", required=True)
    spay.add_argument("--decision", required=True)
    spay.add_argument("--basis")
    spay.add_argument("--best-score", type=float)
    spay.add_argument("--reasoning")
    spay.add_argument("--timestamp-ms", type=int)
    spay.add_argument("--time-start-ms", type=int, required=True)
    spay.add_argument("--time-end-ms", type=int, required=True)
    spay.add_argument("--goal-target", default="score")
    spay.add_argument("--goal-direction", default="higher")
    spay.add_argument("--split-mode", default="val_test")
    spay.add_argument("--promoted", action="store_true")
    spay.add_argument("--regraded", action="store_true")
    spay.add_argument("--extra-tag", action="append")
    spay.set_defaults(func=cmd_submit_payload)

    cpay = sub.add_parser("case-payloads")
    cpay.add_argument("--experiment-id", required=True)
    cpay.add_argument("--results-jsonl", required=True)
    cpay.add_argument("--iteration", type=int, required=True)
    cpay.add_argument("--split", required=True)
    cpay.add_argument("--sha", required=True)
    cpay.add_argument("--grader-version", type=int, default=1)
    cpay.add_argument("--timestamp-ms", type=int)
    cpay.add_argument("--batch-size", type=int, default=50)
    cpay.add_argument("--total-planned-events", type=int)
    cpay.set_defaults(func=cmd_case_payloads)

    rn = sub.add_parser("render-narrative")
    rn.add_argument("--config", required=True)
    rn.add_argument("--out", required=True)
    rn.add_argument("--summary")
    rn.set_defaults(func=cmd_render_narrative)

    ib = sub.add_parser("init-baseline")
    ib.add_argument("--config", required=True)
    ib.add_argument("--sha")
    ib.add_argument("--val-stdout")
    ib.add_argument("--select-stdout")
    ib.add_argument("--test-stdout")
    ib.add_argument("--all-stdout")
    ib.add_argument("--val-jsonl")
    ib.add_argument("--select-jsonl")
    ib.add_argument("--test-jsonl")
    ib.add_argument("--all-jsonl")
    ib.add_argument("--split-mode", choices=("val_test", "three_way", "all_rows"))
    ib.add_argument("--target", choices=("score", "cost_usd", "latency_s"))
    ib.add_argument("--direction", choices=("higher", "lower"))
    ib.add_argument("--max-runs", type=int)
    ib.add_argument("--min-shippable-delta", type=float)
    ib.add_argument("--reachable-ceiling", type=float)
    ib.add_argument("--judge-flip-rate", type=float)
    ib.add_argument("--guardrails-json")
    ib.add_argument("--experiment-id")
    ib.add_argument("--reasoning")
    ib.add_argument("--time-start")
    ib.add_argument("--time-end")
    ib.add_argument("--result-out")
    ib.add_argument("--narrative-out")
    ib.add_argument("--narrative-summary")
    ib.add_argument("--payload-out")
    ib.add_argument("--force-record", action="store_true")
    ib.set_defaults(func=cmd_init_baseline)

    fi = sub.add_parser("finish-iteration")
    fi.add_argument("--config", required=True)
    fi.add_argument("--iteration", type=int, required=True)
    fi.add_argument("--sha", required=True)
    fi.add_argument("--change", required=True)
    fi.add_argument("--reasoning")
    fi.add_argument("--time-start", required=True, help="ISO-8601 UTC start timestamp")
    fi.add_argument("--time-end", help="ISO-8601 UTC end timestamp (defaults to now UTC)")
    fi.add_argument("--split-mode", choices=("val_test", "three_way", "all_rows"))
    fi.add_argument("--target", choices=("score", "cost_usd", "latency_s"))
    fi.add_argument("--direction", choices=("higher", "lower"))
    fi.add_argument("--min-delta", type=float)
    fi.add_argument("--experiment-id")
    fi.add_argument("--best-val")
    fi.add_argument("--cand-val")
    fi.add_argument("--best-select")
    fi.add_argument("--cand-select")
    fi.add_argument("--best-test")
    fi.add_argument("--cand-test")
    fi.add_argument("--best-all")
    fi.add_argument("--cand-all")
    fi.add_argument("--cand-val-jsonl")
    fi.add_argument("--cand-select-jsonl")
    fi.add_argument("--cand-test-jsonl")
    fi.add_argument("--cand-all-jsonl")
    fi.add_argument("--cand-headline-jsonl")
    fi.add_argument("--target-ceiling", type=float)
    fi.add_argument("--guardrails-json")
    fi.add_argument("--hold-floors-json")
    fi.add_argument("--memorization-verdict", choices=("clean", "explained", "memorized"), default="clean")
    fi.add_argument(
        "--lever-layer",
        choices=("retrieval", "tool_io", "preprocessing", "control_flow", "postprocessing", "model_params", "prompt", "code_and_prompt"),
    )
    fi.add_argument("--change-class", choices=("REQUIRED", "TUNE"))
    fi.add_argument("--suspicion-checked", action="store_true")
    fi.add_argument("--dry-run", action="store_true")
    fi.add_argument("--result-out")
    fi.add_argument("--narrative-out")
    fi.add_argument("--narrative-summary")
    fi.add_argument("--payload-out")
    fi.set_defaults(func=cmd_finish_iteration)

    vf = sub.add_parser("verify-final")
    vf.add_argument("--config", required=True)
    vf.set_defaults(func=cmd_verify_final)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
