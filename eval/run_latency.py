"""Task 4: Client-Side SSE End-to-End & Per-Stage Latency Benchmark.

Starts the real FastAPI app locally on an ephemeral `127.0.0.1` port via Uvicorn
with `SEMANTIC_CACHE_ENABLED=false` and an isolated in-memory eval document
manifest matching `rag_documents_eval` active versions (zero writes to
production MongoDB or `rag_documents`).

Streams all questions in `eval/golden_set.jsonl` through `POST /chat/stream`
after `W` discarded warm-up queries, recording:
- Client-side SSE wire timings: `client_ttft_ms`, `llm_ttft_ms`, `end_to_end_ms`
- Server-side per-stage timings via Prometheus `/metrics` histogram `_sum` deltas:
  `query_rewrite_ms`, `retrieval_ms`, `rerank_ms`, `llm_total_ms`
- Summary statistics (`p50`, `p95`, `mean`, `max`), machine specs, model names,
  network topology, and cache state (`semantic_cache_enabled: false`).
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import socket
import statistics
import sys
import threading
import time
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
EVAL_DIR = REPO_ROOT / "eval"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from app.documents.models import DocumentStatus  # noqa: E402
from app.shared.config import settings  # noqa: E402
from eval.run_retrieval_ablation import (  # noqa: E402
    DEFAULT_EVAL_COLLECTION,
    DeterministicOfflineEmbeddings,
    _collect_corpus_manifest,
    _git_commit,
    _index_corpus,
    _load_golden_rows,
    _machine_info,
    validate_eval_collection,
)
from eval.validate_golden_set import DEFAULT_GOLDEN_SET, validate_golden_set  # noqa: E402


DEFAULT_RESULTS_DIR = EVAL_DIR / "results"
_STAGE_SUM_RE = re.compile(
    r'^rag_stage_duration_seconds_sum\{stage="([^"]+)"\}\s+([0-9.eE+-]+)\s*$',
    flags=re.MULTILINE,
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _percentile(values: list[float], pct: float) -> float | None:
    """Linear-interpolation percentile (0..100)."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + frac * (ordered[hi] - ordered[lo]), 2)


def _summarize_ms(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "p50_ms": None, "p95_ms": None, "mean_ms": None, "max_ms": None}
    return {
        "n": len(values),
        "p50_ms": _percentile(values, 50.0),
        "p95_ms": _percentile(values, 95.0),
        "mean_ms": round(statistics.fmean(values), 2),
        "max_ms": round(max(values), 2),
    }


def _parse_stage_sums(metrics_text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for stage, raw_val in _STAGE_SUM_RE.findall(metrics_text):
        out[stage] = float(raw_val)
    return out


class _EvalDocumentsCollection:
    """Minimal read-only collection stub supplying active_version_ids for eval."""

    def __init__(self, active_version_ids: tuple[str, ...]) -> None:
        self._docs = [
            {
                "status": DocumentStatus.INDEXED.value,
                "active_version_id": vid,
            }
            for vid in active_version_ids
        ]

    def find(self, query: dict[str, Any], projection: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return list(self._docs)


class _EmptyCollection:
    def find(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    def find_one(self, *args: Any, **kwargs: Any) -> None:
        return None


class _EvalInMemoryDatabase:
    """Minimal MongoDB database stub exposing `documents` and empty sibling collections."""

    def __init__(self, active_version_ids: tuple[str, ...]) -> None:
        self._documents = _EvalDocumentsCollection(active_version_ids)
        self._empty = _EmptyCollection()

    def __getitem__(self, name: str) -> Any:
        if name == "documents":
            return self._documents
        return self._empty


class _OfflineStreamingLLM:
    """Deterministic async streaming LLM stub for `--offline-smoke`."""

    async def astream(self, prompt_value: Any):
        from langchain_core.messages import AIMessageChunk

        await asyncio.sleep(0.01)
        yield AIMessageChunk(content="Offline ")
        await asyncio.sleep(0.01)
        yield AIMessageChunk(
            content="streamed answer [1].",
            usage_metadata={"input_tokens": 40, "output_tokens": 6, "total_tokens": 46},
        )


def _start_local_uvicorn(target_app: Any, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(
        target_app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("Local Uvicorn server failed to start within 10s.")
    return server, thread


async def _measure_one_sse_query(
    client: httpx.AsyncClient,
    base_url: str,
    question: str,
) -> dict[str, Any]:
    before_metrics = _parse_stage_sums((await client.get(f"{base_url}/metrics")).text)

    t_submit = time.perf_counter()
    t_start: float | None = None
    t_metadata: float | None = None
    t_first_delta: float | None = None
    t_terminal: float | None = None
    terminal_event: str | None = None
    error_code: str | None = None
    delta_count = 0
    answer_chars = 0
    http_status = 0

    async with client.stream(
        "POST",
        f"{base_url}/chat/stream",
        json={"question": question},
        timeout=120.0,
    ) as resp:
        http_status = resp.status_code
        if http_status != 200:
            body = (await resp.aread()).decode("utf-8", errors="replace")
            return {
                "ok": False,
                "http_status": http_status,
                "error": f"HTTP_{http_status}: {body[:200]}",
            }

        current_event: str | None = None
        async for raw_line in resp.aiter_lines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("event:"):
                current_event = line.removeprefix("event:").strip()
            elif line.startswith("data:") and current_event is not None:
                now = time.perf_counter()
                payload_str = line.removeprefix("data:").strip()
                payload = json.loads(payload_str)
                if current_event == "start" and t_start is None:
                    t_start = now
                elif current_event == "metadata" and t_metadata is None:
                    t_metadata = now
                elif current_event == "delta":
                    if t_first_delta is None:
                        t_first_delta = now
                    delta_count += 1
                    answer_chars += len(str(payload.get("content") or ""))
                elif current_event in ("done", "error"):
                    t_terminal = now
                    terminal_event = current_event
                    if current_event == "error":
                        err_obj = payload.get("error") or {}
                        error_code = str(err_obj.get("code") or "SSE_ERROR")
                current_event = None

    after_metrics = _parse_stage_sums((await client.get(f"{base_url}/metrics")).text)

    def _delta_ms(stage: str) -> float:
        return round(max(0.0, after_metrics.get(stage, 0.0) - before_metrics.get(stage, 0.0)) * 1000.0, 2)

    end_to_end_ms = round((t_terminal - t_submit) * 1000.0, 2) if t_terminal is not None else None
    client_ttft_ms = round((t_first_delta - t_submit) * 1000.0, 2) if t_first_delta is not None else None
    llm_ttft_ms = (
        round((t_first_delta - t_start) * 1000.0, 2)
        if (t_first_delta is not None and t_start is not None)
        else None
    )
    llm_wire_total_ms = (
        round((t_terminal - t_start) * 1000.0, 2)
        if (t_terminal is not None and t_start is not None)
        else None
    )

    return {
        "ok": terminal_event == "done" and http_status == 200,
        "http_status": http_status,
        "terminal_event": terminal_event,
        "error": error_code,
        "delta_count": delta_count,
        "answer_chars": answer_chars,
        "stages_ms": {
            "query_rewrite_ms": _delta_ms("rewrite"),
            "retrieval_ms": _delta_ms("retrieval"),
            "rerank_ms": _delta_ms("rerank"),
            "llm_ttft_ms": llm_ttft_ms,
            "llm_total_ms": _delta_ms("generation"),
            "llm_wire_total_ms": llm_wire_total_ms,
            "client_ttft_ms": client_ttft_ms,
            "end_to_end_ms": end_to_end_ms,
        },
    }


async def run_latency_benchmark(
    *,
    golden_path: Path = DEFAULT_GOLDEN_SET,
    collection_name: str = DEFAULT_EVAL_COLLECTION,
    warmup_count: int = 3,
    inter_query_delay_seconds: float = 1.2,
    reranker_enabled: bool = False,
    reranker_model: str | None = None,
    hybrid_search_enabled: bool = False,
    sparse_backend: str = "legacy_match_text",
    offline_smoke: bool = False,
    results_dir: Path = DEFAULT_RESULTS_DIR,
    tag: str | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    validation = validate_golden_set(golden_path, require_frozen=not offline_smoke)
    if not validation["ok"]:
        raise RuntimeError("Golden set validation failed:\n" + "\n".join(validation["errors"]))

    safe_collection = validate_eval_collection(collection_name)
    all_rows = _load_golden_rows(golden_path, "all")
    manifest_rows = list(all_rows)
    if DEFAULT_GOLDEN_SET.is_file() and golden_path.resolve() != DEFAULT_GOLDEN_SET.resolve():
        manifest_rows.extend(_load_golden_rows(DEFAULT_GOLDEN_SET, "all"))
    manifest = _collect_corpus_manifest(manifest_rows)

    from types import SimpleNamespace
    import app.main as main_mod
    from app.infrastructure.metrics import PrometheusMetricsRecorder
    from app.infrastructure.qdrant_vector_index import QdrantVectorIndex
    from app.rag.vector_index import VectorFilter
    from app.shared.observability import NoOpTracer, set_metrics_recorder

    recorder = PrometheusMetricsRecorder()
    set_metrics_recorder(recorder)

    connection = None
    stack = ExitStack()
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None

    try:
        # Force cold cache and isolated eval collection on settings
        for attr, val in (
            ("semantic_cache_enabled", False),
            ("qdrant_collection", safe_collection),
            ("reranker_enabled", reranker_enabled),
            ("reranker_model", reranker_model or settings.reranker_model),
            ("hybrid_search_enabled", hybrid_search_enabled),
            ("hybrid_sparse_backend", sparse_backend),
            ("tool_use_enabled", False),
            ("agentic_mode_enabled", False),
            ("corrective_rag_enabled", False),
            ("multi_query_enabled", False),
            ("rate_limit_enabled", False),
            ("metrics_enabled", True),
        ):
            stack.enter_context(patch.object(settings, attr, val))

        if offline_smoke:
            from qdrant_client import QdrantClient

            qdrant_client = QdrantClient(":memory:")
            vector_index = QdrantVectorIndex(qdrant_client, safe_collection, sparse_backend=sparse_backend)
            embeddings = DeterministicOfflineEmbeddings()
            active_version_ids, _, _ = _index_corpus(vector_index, embeddings, manifest)
            stack.enter_context(patch("app.rag.retriever.get_embeddings", return_value=embeddings))
            stack.enter_context(patch("app.chat.pipeline.get_llm", return_value=_OfflineStreamingLLM()))
            llm_model_name = "offline_streaming_stub"
            embedding_model_name = "deterministic_trigram_64d_offline"
            network_note = "In-process offline smoke (127.0.0.1 Uvicorn SSE -> :memory: Qdrant + stub LLM)."
            inter_query_delay_seconds = 0.0
        else:
            from app.infrastructure.qdrant import QdrantConnection

            connection = QdrantConnection()
            status = connection.connect()
            if not status.ok or connection.client is None:
                raise RuntimeError(f"Qdrant connection failed: {status.code} ({status.message})")
            qdrant_client = connection.client
            vector_index = QdrantVectorIndex(qdrant_client, safe_collection, sparse_backend=sparse_backend)
            active_version_ids = tuple(e["version_id"] for e in manifest if e["is_active"])
            for entry in manifest:
                if vector_index.count(VectorFilter(version_id=entry["version_id"])) <= 0:
                    raise RuntimeError(
                        f"Eval collection '{safe_collection}' missing chunks for {entry['rel_path']}. "
                        "Run Task 2 indexing first."
                    )
            llm_model_name = settings.llm_model
            embedding_model_name = settings.embedding_model
            qdrant_host = (
                settings.qdrant_url.get_secret_value().split("//")[-1].split("/")[0]
                if settings.qdrant_url
                else "unknown"
            )
            network_note = (
                f"Local HTTP/1.1 SSE client -> local Uvicorn (127.0.0.1) -> "
                f"Qdrant ({qdrant_host}, collection={safe_collection}), "
                f"Google Gemini Embeddings ({embedding_model_name}), "
                f"Groq Cloud LLM ({llm_model_name}); in-memory eval manifest for active_version_ids."
            )

        eval_db = _EvalInMemoryDatabase(active_version_ids)
        main_mod.app.state.cloud_connections = SimpleNamespace(
            mongodb=SimpleNamespace(database=eval_db),
            qdrant=SimpleNamespace(client=qdrant_client),
        )
        main_mod.app.state.tracer = NoOpTracer()
        main_mod.app.state.rate_limiter = None

        port = _find_free_port()
        base_url = f"http://127.0.0.1:{port}"
        server, thread = _start_local_uvicorn(main_mod.app, port)

        warmup_rows = all_rows[:warmup_count]
        warmup_results: list[dict[str, Any]] = []
        measured_results: list[dict[str, Any]] = []

        async with httpx.AsyncClient() as client:
            for idx, row in enumerate(warmup_rows, start=1):
                print(f"[warmup {idx}/{len(warmup_rows)}] {row['id']}...")
                res = await _measure_one_sse_query(client, base_url, row["question"])
                warmup_results.append({"id": row["id"], **res})
                if inter_query_delay_seconds > 0:
                    await asyncio.sleep(inter_query_delay_seconds)

            for idx, row in enumerate(all_rows, start=1):
                print(f"[{idx}/{len(all_rows)}] Measuring {row['id']} ({row['category']})...")
                res = await _measure_one_sse_query(client, base_url, row["question"])
                if not res["ok"] and not offline_smoke:
                    # Single retry after short backoff on transient provider failure, logged transparently
                    print(f"  [retry] {row['id']} failed ({res.get('error')}); sleeping 8s and retrying once...")
                    await asyncio.sleep(8.0)
                    retry_res = await _measure_one_sse_query(client, base_url, row["question"])
                    retry_res["retried"] = True
                    res = retry_res
                else:
                    res["retried"] = False
                measured_results.append(
                    {
                        "id": row["id"],
                        "category": row["category"],
                        "split": row["split"],
                        "language": row["language"],
                        "should_refuse": row["should_refuse"],
                        **res,
                    }
                )
                if inter_query_delay_seconds > 0 and idx < len(all_rows):
                    await asyncio.sleep(inter_query_delay_seconds)
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5.0)
        stack.close()
        if connection is not None:
            connection.close()

    ok_cases = [c for c in measured_results if c["ok"]]
    stage_names = (
        "query_rewrite_ms",
        "retrieval_ms",
        "rerank_ms",
        "llm_ttft_ms",
        "llm_total_ms",
        "client_ttft_ms",
        "end_to_end_ms",
    )
    stage_summary = {
        name: _summarize_ms(
            [
                float(c["stages_ms"][name])
                for c in ok_cases
                if c["stages_ms"].get(name) is not None
            ]
        )
        for name in stage_names
    }

    timestamp = datetime.now(timezone.utc)
    stamp = timestamp.strftime("%Y%m%d_%H%M%S")
    report = {
        "task": "task_4_latency",
        "timestamp_utc": timestamp.isoformat(),
        "git_commit": _git_commit(),
        "dataset": golden_path.resolve().relative_to(REPO_ROOT).as_posix(),
        "total_questions": len(all_rows),
        "successful_queries": len(ok_cases),
        "failed_queries": len(measured_results) - len(ok_cases),
        "retried_queries": sum(1 for c in measured_results if c.get("retried")),
        "warmup_discarded": len(warmup_results),
        "offline_smoke": offline_smoke,
        "valid_for_cv": bool(not offline_smoke and validation["needs_human_review_count"] == 0),
        "seed": 42,
        "percentile_method": "linear_interpolation",
        "models": {
            "llm_model": llm_model_name,
            "embedding_model": embedding_model_name,
            "reranker_enabled": reranker_enabled,
            "reranker_model": (reranker_model or settings.reranker_model) if reranker_enabled else "none (PassThrough)",
        },
        "cache_state": {
            "semantic_cache_enabled": False,
        },
        "config": {
            "transport": "POST /chat/stream (SSE)",
            "qdrant_collection": safe_collection,
            "hybrid_search_enabled": hybrid_search_enabled,
            "sparse_backend": sparse_backend,
            "reranker_enabled": reranker_enabled,
            "reranker_model": (reranker_model or settings.reranker_model) if reranker_enabled else "none (PassThrough)",
            "top_k": 5,
            "inter_query_delay_seconds": inter_query_delay_seconds,
        },
        "network_assumptions": network_note,
        "machine_info": _machine_info(),
        "summary_ms": stage_summary,
        "warmup_cases": warmup_results,
        "cases": measured_results,
    }

    results_dir.mkdir(parents=True, exist_ok=True)
    prefix = "latency_offline_smoke" if offline_smoke else "latency"
    if tag:
        prefix = f"{prefix}_{tag}"
    json_path = results_dir / f"{prefix}_{stamp}.json"
    md_path = results_dir / f"{prefix}_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    return report, json_path, md_path


def _render_markdown(report: dict[str, Any]) -> str:
    m = report["machine_info"]
    lines = [
        "# Latency Benchmark Report (`POST /chat/stream` SSE)",
        "",
        f"- **Generated (UTC)**: `{report['timestamp_utc']}`",
        f"- **Git Commit**: `{report['git_commit']}`",
        f"- **Dataset**: `{report['dataset']}` (`n={report['successful_queries']}/{report['total_questions']}` OK, `{report['warmup_discarded']}` warm-up queries discarded, `{report['retried_queries']}` retried)",
        f"- **Valid for CV**: `{report['valid_for_cv']}` (`offline_smoke={report['offline_smoke']}`)",
        f"- **Models**: LLM=`{report['models']['llm_model']}` | Embedding=`{report['models']['embedding_model']}` | Reranker=`{report['models']['reranker_model']}`",
        f"- **Cache**: `semantic_cache_enabled={report['cache_state']['semantic_cache_enabled']}`",
        f"- **Machine**: `{m['os']}` | CPU=`{m['processor']}` ({m['cpu_count']} cores) | RAM=`{m['ram_gb']} GB` | Python=`{m['python_version']}`",
        f"- **Network**: {report['network_assumptions']}",
        "",
        "## Per-Stage & End-to-End Latency Breakdown (ms)",
        "",
        "| Stage | n | p50 (ms) | p95 (ms) | Mean (ms) | Max (ms) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    labels = [
        ("query_rewrite_ms", "Query Rewrite (server)"),
        ("retrieval_ms", "Retrieval — Embed + Qdrant (server)"),
        ("rerank_ms", "Rerank (server)"),
        ("llm_ttft_ms", "LLM TTFT (`start` -> first `delta`)"),
        ("llm_total_ms", "LLM Generation Total (server)"),
        ("client_ttft_ms", "**Client SSE TTFT (`submit` -> first `delta`)**"),
        ("end_to_end_ms", "**Client SSE End-to-End (`submit` -> `done`)**"),
    ]
    for key, label in labels:
        s = report["summary_ms"][key]
        lines.append(
            f"| {label} | {s['n']} | {s['p50_ms']} | {s['p95_ms']} | {s['mean_ms']} | {s['max_ms']} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Task 4 SSE Latency Benchmark.")
    parser.add_argument("--golden-set", type=Path, default=DEFAULT_GOLDEN_SET)
    parser.add_argument("--collection", type=str, default=DEFAULT_EVAL_COLLECTION)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--delay", type=float, default=1.2, help="Seconds between queries to avoid provider RPM throttling.")
    parser.add_argument("--reranker-enabled", action="store_true")
    parser.add_argument("--reranker-model", type=str, default=None)
    parser.add_argument("--hybrid-search-enabled", action="store_true")
    parser.add_argument(
        "--sparse-backend",
        choices=("legacy_match_text", "qdrant_bm25"),
        default="legacy_match_text",
    )
    parser.add_argument("--offline-smoke", action="store_true")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--tag", type=str, default=None)
    args = parser.parse_args()

    report, json_path, md_path = asyncio.run(
        run_latency_benchmark(
            golden_path=args.golden_set,
            collection_name=args.collection,
            warmup_count=args.warmup,
            inter_query_delay_seconds=args.delay,
            reranker_enabled=args.reranker_enabled,
            reranker_model=args.reranker_model,
            hybrid_search_enabled=args.hybrid_search_enabled,
            sparse_backend=args.sparse_backend,
            offline_smoke=args.offline_smoke,
            results_dir=args.results_dir,
            tag=args.tag,
        )
    )
    print(f"Wrote JSON: {json_path}")
    print(f"Wrote MD:   {md_path}")
    for key in ("retrieval_ms", "llm_ttft_ms", "client_ttft_ms", "end_to_end_ms"):
        s = report["summary_ms"][key]
        print(f"  {key:16s}: p50={s['p50_ms']}ms p95={s['p95_ms']}ms mean={s['mean_ms']}ms max={s['max_ms']}ms (n={s['n']})")


if __name__ == "__main__":
    main()
