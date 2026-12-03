"""Task 5 End-to-End Agentic Text-to-SQL Evaluation Runner.

Runs `ChatOrchestrator` (`tools_enabled=True`, `agentic_mode=True`,
`excel_sql_enabled=True`, `STORAGE_BACKEND=local`) over `eval/text2sql/questions.jsonl`
(25 questions across 7 categories: simple_aggregation, filtered_aggregation,
group_by_order_limit, multi_table_join, hybrid_sql_rag, tricky_self_correction,
and unanswerable).

Supports:
  - `--offline-smoke`: Deterministic scripted model (including a scripted
    1-step SQL self-correction case) for zero-network CI plumbing checks.
  - Live mode (default): Runs real Groq LLM (`settings.llm_model`) with real
    `sql_guard` + locked-down `DuckDBSqlExecutor` + Qdrant `rag_documents_eval`
    (for hybrid_sql_rag cases).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.chat.agent import AgenticRunner  # noqa: E402
from app.chat.orchestrator import ChatOrchestrator  # noqa: E402
from app.documents.excel.sql_service import ExcelSqlService  # noqa: E402
from app.documents.excel.tabular import extract_workbook_tables  # noqa: E402
from app.documents.models import (  # noqa: E402
    DocumentRecord,
    DocumentStatus,
    DocumentTableCatalogRecord,
    TableColumnSchema,
)
from app.documents.queries import DocumentQueries  # noqa: E402
from app.infrastructure.duckdb_executor import DuckDBSqlExecutor  # noqa: E402
from app.rag.llm import get_llm  # noqa: E402
from app.shared.config import settings  # noqa: E402

QUESTIONS_PATH = REPO_ROOT / "eval" / "text2sql" / "questions.jsonl"
RESULTS_DIR = REPO_ROOT / "eval" / "results"
CORPUS_DIR = REPO_ROOT / "backend" / "evaluation" / "datasets" / "corpus"

WORKBOOK_PATHS: list[Path] = [
    REPO_ROOT / "data" / "hr_employees_mock.xlsx",
    REPO_ROOT / "eval" / "text2sql" / "fixtures" / "hr_departments_budget.xlsx",
    REPO_ROOT / "data" / "prompt" / "enterprise_it_knowledge_base.xlsx",
]

REFUSAL_MARKERS = (
    "không có",
    "không tồn tại",
    "không tìm thấy",
    "không chứa",
    "không được cung cấp",
    "không có thông tin",
    "không có dữ liệu",
    "không có cột",
    "chưa có thông tin",
    "chưa có dữ liệu",
    "thiếu cột",
    "does not contain",
    "not found",
    "no column",
    "no data",
    "not available",
    "cannot be determined",
    "cannot answer",
    "không thể tính",
    "không thể xác định",
    "không thể liệt kê",
)


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return "unknown"


def _wilson_ci(successes: int, n: int, z: float = 1.959963984540054) -> list[float]:
    if n <= 0:
        return [0.0, 0.0]
    p = successes / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z * z) / (4.0 * n * n))
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def _det_uuid(seed_idx: int) -> str:
    return str(UUID(int=seed_idx, version=4))


class _InMemoryRepo:
    def __init__(
        self,
        documents: list[DocumentRecord],
        catalog_records: list[DocumentTableCatalogRecord],
    ) -> None:
        self._documents = list(documents)
        self._catalog = list(catalog_records)

    def count_documents_for_tools(self, *, include_deleted: bool = False) -> int:
        return len(self._documents)

    def list_documents_for_tools(
        self, *, include_deleted: bool = False, offset: int = 0, limit: int = 20
    ) -> list[DocumentRecord]:
        return self._documents[offset : offset + limit]

    def list_documents(
        self, *, include_deleted: bool = False, offset: int = 0, limit: int = 500
    ) -> list[DocumentRecord]:
        return self._documents[offset : offset + limit]

    def list_tables_for_versions(
        self, version_ids: list[str], *, tenant_id: str = "default"
    ) -> list[DocumentTableCatalogRecord]:
        allowed = set(version_ids)
        return [r for r in self._catalog if r.version_id in allowed and r.tenant_id == tenant_id]


class _TracingExcelSqlService(ExcelSqlService):
    """Subclasses ExcelSqlService to record every `run_sql` envelope without modifying backend/app."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.trace_events: list[dict[str, Any]] = []

    def reset_trace(self) -> None:
        self.trace_events = []

    def execute_query(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        t0 = time.perf_counter()
        envelope = super().execute_query(*args, **kwargs)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        sql_arg = kwargs.get("sql")
        if sql_arg is None and args:
            sql_arg = args[0]
        ok = bool(envelope.get("ok"))
        data = envelope.get("data") if ok else {}
        err = envelope.get("error") if not ok else {}
        self.trace_events.append(
            {
                "sql": sql_arg,
                "ok": ok,
                "error_code": err.get("code") if isinstance(err, dict) else None,
                "error_message": err.get("message") if isinstance(err, dict) else None,
                "row_count": len(data.get("rows", [])) if isinstance(data, dict) else 0,
                "truncated": bool(data.get("truncated", False)) if isinstance(data, dict) else False,
                "rows": data.get("rows", []) if isinstance(data, dict) else [],
                "elapsed_ms": elapsed_ms,
            }
        )
        return envelope


def _build_fixtures(parquet_dir: Path) -> tuple[_InMemoryRepo, dict[str, str]]:
    documents: list[DocumentRecord] = []
    catalog_records: list[DocumentTableCatalogRecord] = []
    corpus_texts: dict[str, str] = {}
    seed = 500

    for path in sorted(list(CORPUS_DIR.glob("*.md")) + list(CORPUS_DIR.glob("*.txt"))):
        corpus_texts[path.name] = path.read_text(encoding="utf-8")
        seed += 1
        doc_id = _det_uuid(seed)
        seed += 1
        ver_id = _det_uuid(seed)
        documents.append(
            DocumentRecord(
                document_id=doc_id,
                file_name=path.name,
                active_version_id=ver_id,
                status=DocumentStatus.INDEXED,
                tenant_id="default",
            )
        )

    for wb_path in WORKBOOK_PATHS:
        extracted = extract_workbook_tables(wb_path.read_bytes())
        seed += 1
        doc_id = _det_uuid(seed)
        seed += 1
        ver_id = _det_uuid(seed)
        documents.append(
            DocumentRecord(
                document_id=doc_id,
                file_name=wb_path.name,
                active_version_id=ver_id,
                status=DocumentStatus.INDEXED,
                tenant_id="default",
            )
        )
        for tbl in extracted:
            if tbl.table_name == "readme":
                continue
            seed += 1
            cat_id = _det_uuid(seed)
            parquet_key = f"default/{doc_id}/{ver_id}/tables/{tbl.table_name}.parquet"
            target = parquet_dir / parquet_key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tbl.parquet_bytes)
            catalog_records.append(
                DocumentTableCatalogRecord(
                    catalog_id=cat_id,
                    tenant_id="default",
                    document_id=doc_id,
                    version_id=ver_id,
                    table_name=tbl.table_name,
                    sheet_name=tbl.sheet_name,
                    parquet_key=parquet_key,
                    row_count=tbl.row_count,
                    columns=[
                        TableColumnSchema(
                            name=col.name,
                            original_name=col.original_name,
                            type=col.data_type,
                            nullable=col.nullable,
                            description=col.description,
                            has_formula_values=col.has_formula_values,
                            is_free_text=col.is_free_text,
                        )
                        for col in tbl.columns
                    ],
                    sample_rows=list(tbl.sample_rows),
                    has_formula_values=tbl.has_formula_values,
                )
            )

    return _InMemoryRepo(documents, catalog_records), corpus_texts


def _make_local_rag_search_fn(corpus_texts: dict[str, str]):
    from app.rag.splitter import split_documents

    chunks: list[Document] = []
    for name, text in corpus_texts.items():
        base = Document(
            page_content=text,
            metadata={"document_id": f"doc-{name}", "version_id": f"ver-{name}", "file_name": name},
        )
        for idx, chunk in enumerate(split_documents([base])):
            chunk.metadata["chunk_id"] = f"local-{name}-{idx}"
            chunk.metadata["chunk_index"] = idx
            chunks.append(chunk)

    def _tokens(text: str) -> set[str]:
        return {t for t in re.findall(r"[0-9a-zA-ZÀ-ỹ_/]+", text.lower()) if len(t) >= 2}

    def _retrieve(query: str, top_k: int = 3) -> list[Document]:
        q_toks = _tokens(query)
        scored: list[tuple[int, int, Document]] = []
        for pos, chunk in enumerate(chunks):
            ov = len(q_toks & _tokens(chunk.page_content))
            if ov > 0:
                scored.append((ov, -pos, chunk))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [c for _, _, c in scored[: max(1, top_k)]]

    return _retrieve


class _ScriptedOfflineModel:
    """Offline model that also exercises 1-step SQL self-correction on tricky cases."""

    def __init__(self, case: dict[str, Any]) -> None:
        self._case = case
        self._calls = 0

    def bind_tools(self, schemas: list[dict[str, Any]], tool_choice: str = "auto") -> _ScriptedOfflineModel:
        return self

    async def ainvoke(self, messages: list[BaseMessage], **kwargs: Any) -> AIMessage:
        self._calls += 1
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]

        if not self._case["answerable"]:
            return AIMessage(
                content=f"Không có dữ liệu hoặc cột phù hợp trong bảng để trả lời câu hỏi này ({self._case.get('unanswerable_reason', '')}).",
                usage_metadata={"input_tokens": 100, "output_tokens": 25, "total_tokens": 125},
            )

        # Simulate a first-attempt SQL column error on the first tricky case to verify self-correction tracking
        if self._case["category"] == "tricky_self_correction" and self._calls == 1:
            return AIMessage(
                content="",
                tool_calls=[{"id": "call_err_1", "name": "run_sql", "args": {"sql": "SELECT nonexistent_col FROM nhansu"}}],
                usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            )

        if not tool_msgs or (self._case["category"] == "tricky_self_correction" and self._calls == 2):
            planned: list[dict[str, Any]] = []
            for idx, tname in enumerate(self._case["expected_tools"], start=1):
                if tname == "run_sql":
                    planned.append({"id": f"call_{self._calls}_{idx}", "name": "run_sql", "args": {"sql": self._case["gold_sql"]}})
                elif tname == "rag_search":
                    planned.append(
                        {
                            "id": f"call_{self._calls}_{idx}",
                            "name": "rag_search",
                            "args": {"query": self._case.get("rag_search_query", self._case["question"]), "top_k": 3},
                        }
                    )
            return AIMessage(
                content="",
                tool_calls=planned,
                usage_metadata={"input_tokens": 110, "output_tokens": 25, "total_tokens": 135},
            )

        parts: list[str] = []
        for tm in tool_msgs:
            env = json.loads(str(tm.content))
            if not env.get("ok"):
                continue
            data = env.get("data", {})
            if tm.name == "run_sql":
                parts.append(f"Kết quả SQL: {json.dumps(data.get('rows', []), ensure_ascii=False)}")
            elif tm.name == "rag_search":
                parts.append(" ".join(h.get("snippet", "") for h in data.get("hits", [])))
        return AIMessage(
            content=(" ".join(parts).strip() or "Đã hoàn tất truy vấn.") + " [1]",
            usage_metadata={"input_tokens": 150, "output_tokens": 40, "total_tokens": 190},
        )


def _norm_val(val: Any) -> Any:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float, Decimal)):
        return float(val)
    if val is None:
        return None
    return str(val).strip().lower()


def _val_equal(a: Any, b: Any, tol: float = 1e-4) -> bool:
    na, nb = _norm_val(a), _norm_val(b)
    if isinstance(na, float) and isinstance(nb, float):
        return abs(na - nb) <= tol or (abs(nb) > 1e-9 and abs(na - nb) / abs(nb) <= tol)
    return na == nb


def _row_matches_gold(actual_row: dict[str, Any], gold_row: dict[str, Any], *, allow_superset: bool) -> bool:
    a_vals = list(actual_row.values())
    g_vals = list(gold_row.values())
    if not allow_superset and len(a_vals) != len(g_vals):
        return False
    if len(a_vals) < len(g_vals):
        return False
    used = [False] * len(a_vals)
    for gv in g_vals:
        found = False
        for i, av in enumerate(a_vals):
            if not used[i] and _val_equal(av, gv):
                used[i] = True
                found = True
                break
        if not found:
            return False
    return True


def _compare_result_sets(
    actual_rows: list[dict[str, Any]],
    gold_rows: list[dict[str, Any]],
    *,
    order_sensitive: bool,
) -> tuple[bool, str]:
    if len(actual_rows) != len(gold_rows):
        return False, f"row_count_mismatch(actual={len(actual_rows)}, gold={len(gold_rows)})"

    for allow_superset, label in ((False, "exact"), (True, "superset_cols")):
        if order_sensitive:
            if all(
                _row_matches_gold(a, g, allow_superset=allow_superset)
                for a, g in zip(actual_rows, gold_rows, strict=True)
            ):
                return True, label
        else:
            used = [False] * len(actual_rows)
            all_ok = True
            for g in gold_rows:
                matched = False
                for i, a in enumerate(actual_rows):
                    if not used[i] and _row_matches_gold(a, g, allow_superset=allow_superset):
                        used[i] = True
                        matched = True
                        break
                if not matched:
                    all_ok = False
                    break
            if all_ok:
                return True, label

    return False, "value_mismatch"


def _is_clean_refusal(answer: str) -> bool:
    lowered = (answer or "").lower()
    return any(marker in lowered for marker in REFUSAL_MARKERS)


async def _run_single_case(
    case: dict[str, Any],
    *,
    llm: Any,
    queries: DocumentQueries,
    sql_service: _TracingExcelSqlService,
    rag_search_fn: Any,
) -> dict[str, Any]:
    sql_service.reset_trace()
    captured_state: dict[str, Any] = {"step_count": 0, "tool_history": []}
    orig_run = AgenticRunner.run

    async def _wrapped_run(self: AgenticRunner, *args: Any, **kwargs: Any):
        answer, sources, state = await orig_run(self, *args, **kwargs)
        captured_state["step_count"] = state.step_count
        captured_state["tool_history"] = list(state.tool_history)
        return answer, sources, state

    orchestrator = ChatOrchestrator(
        llm=llm,
        queries=queries,
        tools_enabled=True,
        agentic_mode=True,
        excel_sql_enabled=True,
        sql_service=sql_service,
        rag_search_fn=rag_search_fn,
        tenant_id="default",
    )

    t0 = time.perf_counter()
    error_str: str | None = None
    answer_text = ""
    route = "UNKNOWN"
    try:
        with patch.object(AgenticRunner, "run", _wrapped_run):
            plan = await orchestrator.prepare_plan(case["question"])
            route = plan.route
            result = await orchestrator.generate_json(plan)
            answer_text = str(result.get("answer", ""))
    except Exception as exc:
        error_str = f"{type(exc).__name__}: {exc}"
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    sql_calls = list(sql_service.trace_events)
    first_sql_ok = bool(sql_calls[0]["ok"]) if sql_calls else False
    any_sql_ok = any(c["ok"] for c in sql_calls)
    self_corrected = (len(sql_calls) >= 2) and (not sql_calls[0]["ok"]) and any_sql_ok
    timeout_hit = any(c.get("error_code") == "TOOL_TIMEOUT" for c in sql_calls)
    row_limit_hit = any(c.get("truncated") for c in sql_calls)

    exec_match = False
    match_detail = "no_sql_executed"
    rag_facts_ok: bool | None = None
    refusal_ok: bool | None = None

    if case["answerable"]:
        ok_sql_calls = [c for c in sql_calls if c["ok"]]
        if ok_sql_calls:
            # Evaluate the final successful SQL call (or any successful SQL call matching gold)
            best_detail = "value_mismatch"
            for call in reversed(ok_sql_calls):
                matched, detail = _compare_result_sets(
                    call["rows"],
                    case["gold_result"],
                    order_sensitive=bool(case.get("order_sensitive", False)),
                )
                if matched:
                    exec_match = True
                    best_detail = detail
                    break
                best_detail = detail
            match_detail = best_detail
        if case.get("expected_rag_facts"):
            lowered_ans = answer_text.lower()
            rag_facts_ok = all(f.lower() in lowered_ans for f in case["expected_rag_facts"])
    else:
        refusal_ok = _is_clean_refusal(answer_text) and error_str is None
        match_detail = "refused_cleanly" if refusal_ok else "failed_to_refuse"

    return {
        "id": case["id"],
        "category": case["category"],
        "answerable": case["answerable"],
        "route": route,
        "step_count": captured_state["step_count"],
        "tools_called": [h["tool"] for h in captured_state["tool_history"]],
        "sql_attempts": len(sql_calls),
        "first_sql_ok": first_sql_ok,
        "self_corrected": self_corrected,
        "timeout_hit": timeout_hit,
        "row_limit_hit": row_limit_hit,
        "execution_match": exec_match if case["answerable"] else None,
        "match_detail": match_detail,
        "rag_facts_ok": rag_facts_ok,
        "refusal_ok": refusal_ok,
        "elapsed_ms": elapsed_ms,
        "error": error_str,
        "answer_preview": answer_text[:400],
        "sql_trace": [
            {
                "sql": c["sql"],
                "ok": c["ok"],
                "error_code": c["error_code"],
                "row_count": c["row_count"],
                "truncated": c["truncated"],
                "elapsed_ms": c["elapsed_ms"],
            }
            for c in sql_calls
        ],
    }


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    ans = [r for r in records if r["answerable"]]
    unans = [r for r in records if not r["answerable"]]
    ans_with_sql = [r for r in ans if r["sql_attempts"] > 0]
    failed_first = [r for r in ans_with_sql if not r["first_sql_ok"]]

    exec_ok = sum(1 for r in ans if r["execution_match"])
    strict_exact = sum(1 for r in ans if r["match_detail"] == "exact")
    first_ok = sum(1 for r in ans if r["first_sql_ok"])
    self_corr_ok = sum(1 for r in failed_first if r["self_corrected"])
    self_corr_exec_ok = sum(1 for r in failed_first if r["self_corrected"] and r["execution_match"])
    refusal_ok = sum(1 for r in unans if r["refusal_ok"])
    timeout_hits = sum(1 for r in records if r["timeout_hit"])
    row_limit_hits = sum(1 for r in records if r["row_limit_hit"])
    steps = [r["step_count"] for r in records]

    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_cat[r["category"]].append(r)

    cat_summary: dict[str, dict[str, Any]] = {}
    for cat, items in by_cat.items():
        if items[0]["answerable"]:
            passed = sum(1 for x in items if x["execution_match"])
        else:
            passed = sum(1 for x in items if x["refusal_ok"])
        cat_summary[cat] = {
            "n": len(items),
            "passed": passed,
            "rate": round(passed / len(items), 4),
            "mean_steps": round(sum(x["step_count"] for x in items) / len(items), 2),
        }

    return {
        "total_questions": len(records),
        "answerable_questions": len(ans),
        "unanswerable_questions": len(unans),
        "errors": sum(1 for r in records if r["error"] is not None),
        "execution_accuracy": {
            "n": len(ans),
            "count": exec_ok,
            "rate": round(exec_ok / len(ans), 4) if ans else 0.0,
            "wilson_ci_95": _wilson_ci(exec_ok, len(ans)),
        },
        "strict_column_exact_accuracy": {
            "n": len(ans),
            "count": strict_exact,
            "rate": round(strict_exact / len(ans), 4) if ans else 0.0,
        },
        "first_attempt_sql_success_rate": {
            "n": len(ans),
            "count": first_ok,
            "rate": round(first_ok / len(ans), 4) if ans else 0.0,
            "wilson_ci_95": _wilson_ci(first_ok, len(ans)),
        },
        "self_correction_recovery_rate": {
            "n_failed_first_attempt": len(failed_first),
            "recovered_sql_ok": self_corr_ok,
            "recovered_and_exec_match": self_corr_exec_ok,
            "rate": round(self_corr_ok / len(failed_first), 4) if failed_first else None,
        },
        "unanswerable_refusal_accuracy": {
            "n": len(unans),
            "count": refusal_ok,
            "rate": round(refusal_ok / len(unans), 4) if unans else 0.0,
            "wilson_ci_95": _wilson_ci(refusal_ok, len(unans)),
        },
        "tool_loop_steps": {
            "mean": round(sum(steps) / len(steps), 2) if steps else 0.0,
            "max": max(steps) if steps else 0,
            "limit": 4,
        },
        "timeout_hit_rate": round(timeout_hits / len(records), 4) if records else 0.0,
        "row_limit_hit_rate": round(row_limit_hits / len(records), 4) if records else 0.0,
        "by_category": cat_summary,
    }


def _render_md(report: dict[str, Any]) -> str:
    s = report["summary"]
    ex = s["execution_accuracy"]
    fa = s["first_attempt_sql_success_rate"]
    sc = s["self_correction_recovery_rate"]
    ur = s["unanswerable_refusal_accuracy"]
    lines = [
        "# Task 5 — Agentic Text-to-SQL Evaluation Report",
        "",
        f"- **Generated (UTC)**: `{report['timestamp_utc']}`",
        f"- **Git Commit**: `{report['git_commit']}`",
        f"- **Mode**: `{'OFFLINE_SMOKE (not valid for CV)' if report['offline_smoke'] else 'LIVE_EVAL'}` | **Valid for CV**: `{report['valid_for_cv']}`",
        f"- **LLM**: `{report['models']['llm_model']}` | **Engine**: `DuckDB (local Parquet, 512MB, max_rows=200)`",
        f"- **Dataset**: `eval/text2sql/questions.jsonl` (`n={s['total_questions']}`: `{s['answerable_questions']}` answerable + `{s['unanswerable_questions']}` unanswerable, errors=`{s['errors']}`)",
        "",
        "## Headline Metrics",
        "",
        "| Metric | Value | 95% Wilson CI |",
        "| :--- | :--- | :--- |",
        f"| **Execution Accuracy** | **{ex['rate']*100:.1f}%** (`{ex['count']}/{ex['n']}`) | `[{ex['wilson_ci_95'][0]*100:.1f}%, {ex['wilson_ci_95'][1]*100:.1f}%]` |",
        f"| Strict Exact-Column Match | {s['strict_column_exact_accuracy']['rate']*100:.1f}% (`{s['strict_column_exact_accuracy']['count']}/{s['strict_column_exact_accuracy']['n']}`) | — |",
        f"| **First-Attempt SQL Success** | **{fa['rate']*100:.1f}%** (`{fa['count']}/{fa['n']}`) | `[{fa['wilson_ci_95'][0]*100:.1f}%, {fa['wilson_ci_95'][1]*100:.1f}%]` |",
        f"| Post-Self-Correction Recovery | `{sc['recovered_sql_ok']}/{sc['n_failed_first_attempt']}` SQL ok (`{sc['recovered_and_exec_match']}` exact match) | — |",
        f"| **Unanswerable Refusal Accuracy** | **{ur['rate']*100:.1f}%** (`{ur['count']}/{ur['n']}`) | `[{ur['wilson_ci_95'][0]*100:.1f}%, {ur['wilson_ci_95'][1]*100:.1f}%]` |",
        f"| Tool-Loop Steps (mean / max) | `{s['tool_loop_steps']['mean']}` / `{s['tool_loop_steps']['max']}` (cap `{s['tool_loop_steps']['limit']}`) | — |",
        f"| Timeout / Row-Limit Hit Rate | `{s['timeout_hit_rate']*100:.1f}%` / `{s['row_limit_hit_rate']*100:.1f}%` | — |",
        "",
        "## Breakdown by Category",
        "",
        "| Category | Passed | n | Rate | Mean Steps |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for cat, stats in s["by_category"].items():
        lines.append(f"| `{cat}` | {stats['passed']} | {stats['n']} | {stats['rate']*100:.1f}% | {stats['mean_steps']} |")

    failures = [
        r for r in report["cases"]
        if (r["answerable"] and not r["execution_match"]) or (not r["answerable"] and not r["refusal_ok"])
    ]
    if failures:
        lines.extend([
            "",
            "## Failed / Mismatched Cases",
            "",
            "| ID | Category | Steps | SQL Attempts | Detail | Error |",
            "| :--- | :--- | ---: | ---: | :--- | :--- |",
        ])
        for f in failures:
            lines.append(
                f"| `{f['id']}` | `{f['category']}` | {f['step_count']} | {f['sql_attempts']} | `{f['match_detail']}` | `{f['error'] or ''}` |"
            )

    return "\n".join(lines) + "\n"


async def run_eval(*, offline_smoke: bool, delay: float) -> dict[str, Any]:
    questions = [
        json.loads(line)
        for line in QUESTIONS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    with tempfile.TemporaryDirectory(prefix="task5_parquet_") as tmp_dir:
        parquet_root = Path(tmp_dir)
        repo, corpus_texts = _build_fixtures(parquet_root)

        def _load_parquet(key: str) -> bytes:
            return (parquet_root / key).read_bytes()

        executor = DuckDBSqlExecutor(
            storage_backend="local",
            local_parquet_loader=_load_parquet,
            memory_limit="512MB",
            threads=2,
            timeout_seconds=15.0,
            max_rows=200,
        )
        sql_service = _TracingExcelSqlService(repository=repo, executor=executor)
        queries = DocumentQueries(repo)  # type: ignore[arg-type]
        rag_search_fn = _make_local_rag_search_fn(corpus_texts)
        live_llm = None if offline_smoke else get_llm()

        records: list[dict[str, Any]] = []
        with (
            patch.object(settings, "storage_backend", "local"),
            patch.object(settings, "excel_parquet_ingestion_enabled", True),
        ):
            for idx, case in enumerate(questions, start=1):
                print(f"[{idx}/{len(questions)}] {case['id']} ({case['category']})...", flush=True)
                model = _ScriptedOfflineModel(case) if offline_smoke else live_llm
                rec = await _run_single_case(
                    case,
                    llm=model,
                    queries=queries,
                    sql_service=sql_service,
                    rag_search_fn=rag_search_fn,
                )
                records.append(rec)
                if not offline_smoke and delay > 0 and idx < len(questions):
                    await asyncio.sleep(delay)

    ts = datetime.now(timezone.utc)
    return {
        "task": "task_5_text2sql_eval",
        "timestamp_utc": ts.isoformat(),
        "git_commit": _git_commit(),
        "dataset": "eval/text2sql/questions.jsonl",
        "offline_smoke": offline_smoke,
        "valid_for_cv": not offline_smoke,
        "seed": 42,
        "models": {
            "llm_model": "scripted_offline" if offline_smoke else settings.llm_model,
            "duckdb_memory_limit": "512MB",
            "duckdb_max_rows": 200,
            "duckdb_timeout_seconds": 15.0,
        },
        "machine_info": {
            "os": platform.platform(),
            "python_version": platform.python_version(),
            "cpu_count": os.cpu_count(),
        },
        "summary": _summarize(records),
        "cases": records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Task 5 Agentic Text-to-SQL evaluation runner.")
    parser.add_argument("--offline-smoke", action="store_true", help="Run zero-network scripted smoke check.")
    parser.add_argument("--delay", type=float, default=1.0, help="Inter-question delay in seconds (live mode).")
    args = parser.parse_args()

    report = asyncio.run(run_eval(offline_smoke=args.offline_smoke, delay=args.delay))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    prefix = "text2sql_smoke_" if args.offline_smoke else "text2sql_"
    json_path = RESULTS_DIR / f"{prefix}{stamp}.json"
    md_path = RESULTS_DIR / f"{prefix}{stamp}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_md(report), encoding="utf-8")

    s = report["summary"]
    print(f"Wrote JSON: {json_path}")
    print(f"Wrote MD:   {md_path}")
    print(
        f"Execution Accuracy: {s['execution_accuracy']['count']}/{s['execution_accuracy']['n']} "
        f"({s['execution_accuracy']['rate']*100:.1f}%) | "
        f"First-Attempt SQL OK: {s['first_attempt_sql_success_rate']['count']}/{s['first_attempt_sql_success_rate']['n']} | "
        f"Refusal OK: {s['unanswerable_refusal_accuracy']['count']}/{s['unanswerable_refusal_accuracy']['n']} | "
        f"Steps mean/max: {s['tool_loop_steps']['mean']}/{s['tool_loop_steps']['max']}"
    )


if __name__ == "__main__":
    main()
