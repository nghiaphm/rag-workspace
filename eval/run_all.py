"""Unified reproducible CLI entrypoint for the `rag-workspace` evaluation suite.

Cross-platform wrapper (works natively on Windows PowerShell without GNU `make`,
and is also invoked by the root `Makefile`).

Examples:
  # Fast offline sanity check (stamps quick_mode=true, not for CV numbers):
  python eval/run_all.py --quick

  # Validate frozen v1 & v2 golden sets + collect live non-overlapping test counts:
  python eval/run_all.py --validate

  # Run individual live suites on v1 or v2:
  python eval/run_all.py --retrieval --dataset v1
  python eval/run_all.py --retrieval --dataset v2 --collection rag_documents_eval_bm25 --sparse-backend qdrant_bm25 --include-multilingual-rerank
  python eval/run_all.py --answer --dataset v2 --collection rag_documents_eval_bm25 --retrieval-mode hybrid --sparse-backend qdrant_bm25
  python eval/run_all.py --latency --dataset v2 --collection rag_documents_eval_bm25 --retrieval-mode hybrid --sparse-backend qdrant_bm25
  python eval/run_all.py --text2sql
  python eval/run_all.py --security
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "eval" / "results"

DATASET_PATHS = {
    "v1": "eval/golden_set.jsonl",
    "v2": "eval/golden_set_v2.jsonl",
}


def _run_step(name: str, cmd: list[str]) -> dict[str, Any]:
    print(f"\n=== [{name}] {' '.join(cmd)} ===", flush=True)
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=REPO_ROOT)
    elapsed_s = round(time.perf_counter() - t0, 2)
    ok = proc.returncode == 0
    print(f"=== [{name}] {'PASS' if ok else 'FAIL'} (exit={proc.returncode}, {elapsed_s}s) ===", flush=True)
    return {
        "step": name,
        "command": cmd,
        "returncode": proc.returncode,
        "ok": ok,
        "elapsed_seconds": elapsed_s,
    }


def _snapshot_results() -> set[Path]:
    if not RESULTS_DIR.exists():
        return set()
    return set(RESULTS_DIR.iterdir())


def _cleanup_new_files(before: set[Path]) -> list[str]:
    if not RESULTS_DIR.exists():
        return []
    removed: list[str] = []
    for path in sorted(set(RESULTS_DIR.iterdir()) - before):
        if not path.is_file():
            continue
        for attempt in range(4):
            try:
                path.unlink()
                removed.append(path.name)
                break
            except PermissionError:
                if attempt == 3:
                    break
                time.sleep(0.15)
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Unified evaluation runner for rag-workspace (v1 & v2)."
    )
    parser.add_argument("--validate", action="store_true", help="Validate frozen v1 & v2 golden sets + collect test counts.")
    parser.add_argument("--retrieval", action="store_true", help="Run live retrieval ablation (test split).")
    parser.add_argument("--answer", action="store_true", help="Run live answer quality eval (test split).")
    parser.add_argument("--latency", action="store_true", help="Run live SSE latency benchmark.")
    parser.add_argument("--text2sql", action="store_true", help="Run live Text-to-SQL eval + AST security audit.")
    parser.add_argument("--security", action="store_true", help="Run offline AST security audit only.")
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Run fast offline sanity check (validation + test counts + AST security + offline smokes). Not valid for CV.",
    )
    parser.add_argument("--all", action="store_true", help="Run the full live evaluation suite for the selected dataset.")
    parser.add_argument(
        "--dataset",
        choices=("v1", "v2"),
        default="v1",
        help="Target golden set version: v1 (eval/golden_set.jsonl) or v2 (eval/golden_set_v2.jsonl).",
    )
    parser.add_argument(
        "--collection",
        default="rag_documents_eval",
        help="Isolated Qdrant evaluation collection (e.g. rag_documents_eval or rag_documents_eval_bm25).",
    )
    parser.add_argument(
        "--sparse-backend",
        choices=("legacy_match_text", "qdrant_bm25"),
        default="legacy_match_text",
        help="Sparse retrieval backend (default: legacy_match_text).",
    )
    parser.add_argument(
        "--retrieval-mode",
        choices=("dense", "sparse", "hybrid"),
        default="dense",
        help="Retrieval mode for --answer and --latency (default: dense).",
    )
    parser.add_argument(
        "--reranker-model",
        default=None,
        help="Optional FlashRank reranker model for --answer/--latency (e.g. ms-marco-MultiBERT-L-12).",
    )
    parser.add_argument(
        "--include-multilingual-rerank",
        action="store_true",
        help="For --retrieval: also run 5th config with ms-marco-MultiBERT-L-12.",
    )
    parser.add_argument(
        "--judge-model",
        default="gemini-3.5-flash-lite",
        help="Independent judge model for --answer (default: gemini-3.5-flash-lite).",
    )
    parser.add_argument("--tag", default=None, help="Optional filename tag for result artifacts.")
    parser.add_argument(
        "--keep-smoke-artifacts",
        action="store_true",
        help="When using --quick, keep generated temporary smoke/audit files in eval/results/.",
    )
    args = parser.parse_args()

    selected = any(
        [
            args.validate,
            args.retrieval,
            args.answer,
            args.latency,
            args.text2sql,
            args.security,
            args.quick,
            args.all,
        ]
    )
    if not selected:
        parser.print_help()
        sys.exit(2)

    py = sys.executable
    golden_path = DATASET_PATHS[args.dataset]
    steps_to_run: list[tuple[str, list[str]]] = []

    if args.quick:
        steps_to_run = [
            ("validate_golden_set_v1", [py, "eval/validate_golden_set.py", "--require-frozen"]),
            ("validate_golden_set_v2", [py, "eval/validate_golden_set.py", "--dataset", "eval/golden_set_v2.jsonl", "--require-frozen"]),
            ("count_tests", [py, "scripts/count_tests.py"]),
            ("security_audit", [py, "eval/text2sql/run_security_audit.py"]),
            ("retrieval_dev_smoke", [py, "eval/run_retrieval_ablation.py", "--split", "dev", "--sparse-backend", "qdrant_bm25", "--offline-smoke"]),
            ("text2sql_offline_smoke", [py, "eval/text2sql/run_text2sql_eval.py", "--offline-smoke"]),
        ]
    else:
        if args.validate or args.all:
            steps_to_run.append(("validate_golden_set_v1", [py, "eval/validate_golden_set.py", "--require-frozen"]))
            steps_to_run.append(("validate_golden_set_v2", [py, "eval/validate_golden_set.py", "--dataset", "eval/golden_set_v2.jsonl", "--require-frozen"]))
            steps_to_run.append(("count_tests", [py, "scripts/count_tests.py"]))
        if args.retrieval or args.all:
            cmd = [
                py,
                "eval/run_retrieval_ablation.py",
                "--golden-set",
                golden_path,
                "--split",
                "test",
                "--collection",
                args.collection,
                "--sparse-backend",
                args.sparse_backend,
                "--no-reindex",
            ]
            if args.include_multilingual_rerank:
                cmd.append("--include-multilingual-rerank")
            if args.tag:
                cmd.extend(["--tag", args.tag])
            steps_to_run.append((f"retrieval_ablation_{args.dataset}", cmd))
        if args.answer or args.all:
            cmd = [
                py,
                "eval/run_answer_eval.py",
                "--golden-set",
                golden_path,
                "--split",
                "test",
                "--collection",
                args.collection,
                "--no-reindex",
                "--retrieval-mode",
                args.retrieval_mode,
                "--sparse-backend",
                args.sparse_backend,
                "--judge-model",
                args.judge_model,
            ]
            if args.reranker_model:
                cmd.extend(["--reranker-model", args.reranker_model])
            if args.dataset == "v2":
                cmd.extend(["--csv", "eval/manual_review_template_v2.csv"])
            if args.tag:
                cmd.extend(["--tag", args.tag])
            steps_to_run.append((f"answer_quality_{args.dataset}", cmd))
        if args.latency or args.all:
            cmd = [
                py,
                "eval/run_latency.py",
                "--golden-set",
                golden_path,
                "--collection",
                args.collection,
                "--warmup",
                "3",
                "--delay",
                "1.2",
                "--sparse-backend",
                args.sparse_backend,
            ]
            if args.retrieval_mode == "hybrid":
                cmd.append("--hybrid-search-enabled")
            if args.reranker_model:
                cmd.extend(["--reranker-enabled", "--reranker-model", args.reranker_model])
            if args.tag:
                cmd.extend(["--tag", args.tag])
            steps_to_run.append((f"latency_sse_{args.dataset}", cmd))
        if args.security or args.text2sql or args.all:
            steps_to_run.append(("security_audit", [py, "eval/text2sql/run_security_audit.py"]))
        if args.text2sql or args.all:
            steps_to_run.append(("text2sql_live", [py, "eval/text2sql/run_text2sql_eval.py", "--delay", "1.0"]))

    before_files = _snapshot_results() if args.quick and not args.keep_smoke_artifacts else set()

    results: list[dict[str, Any]] = []
    for name, cmd in steps_to_run:
        res = _run_step(name, cmd)
        results.append(res)
        if not res["ok"]:
            break

    cleaned_files: list[str] = []
    if args.quick and not args.keep_smoke_artifacts:
        cleaned_files = _cleanup_new_files(before_files)

    all_ok = all(r["ok"] for r in results) and len(results) == len(steps_to_run)
    summary = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": args.dataset,
        "quick_mode": bool(args.quick),
        "valid_for_cv": not bool(args.quick),
        "all_ok": all_ok,
        "steps_completed": len(results),
        "steps_total": len(steps_to_run),
        "cleaned_quick_artifacts": cleaned_files,
        "steps": results,
    }
    print("\n=== Evaluation Runner Summary ===")
    print(json.dumps(summary, indent=2))
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
