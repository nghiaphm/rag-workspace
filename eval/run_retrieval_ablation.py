"""Task 2: Retrieval Ablation Runner (Dense vs Sparse vs Hybrid RRF vs Hybrid+Rerank).

Evaluates the 4 retrieval configurations on `eval/golden_set.jsonl` against an
isolated Qdrant collection (`rag_documents_eval` by default; `rag_documents` blocked).

Enforces evaluation integrity rules:
- Refuses `--split test` unless `eval/golden_set.jsonl` passes `--require-frozen`
  (all `needs_human_review == false`).
- Supports `--offline-smoke` (in-memory Qdrant + deterministic embeddings + fake
  reranker) for zero-network verification, explicitly stamped `valid_for_cv: false`.
- Records full provenance (`git_commit`, `timestamp_utc`, `models`, `machine_info`)
  and 95% Wilson confidence intervals alongside every proportion metric.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid5

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
EVAL_DIR = REPO_ROOT / "eval"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from langchain_core.documents import Document  # noqa: E402
from langchain_core.embeddings import Embeddings  # noqa: E402

from app.rag.indexing import build_vector_records, embed_chunks, parse_and_split  # noqa: E402
from app.rag.loaders.files import load_document  # noqa: E402
from app.rag.reranker import PassThroughReranker, get_reranker  # noqa: E402
from app.rag.retriever import RetrievalMode, get_retriever  # noqa: E402
from app.rag.splitter import split_documents  # noqa: E402
from app.rag.vector_index import VectorFilter  # noqa: E402
from app.shared.config import settings  # noqa: E402
from eval.validate_golden_set import DEFAULT_GOLDEN_SET, validate_golden_set  # noqa: E402


DEFAULT_RESULTS_DIR = EVAL_DIR / "results"
DEFAULT_EVAL_COLLECTION = "rag_documents_eval"
VERSIONED_GROUP_KEY = "eval-doc:remote_work_policy"
VERSIONED_ACTIVE_REL = "eval/fixtures/versions/remote_work_policy_v2.md"
VERSIONED_SUPERSEDED_REL = "eval/fixtures/versions/remote_work_policy_v1.md"


def wilson_ci(successes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    """Compute 95% Wilson score confidence interval for a binomial proportion."""
    if n <= 0:
        return None
    p = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def validate_eval_collection(name: str) -> str:
    """Block production collection `rag_documents` from evaluation writes/queries."""
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValueError("Qdrant eval collection name must not be empty.")
    if cleaned.lower() == "rag_documents":
        raise ValueError("Refusing to run evaluation against production collection 'rag_documents'.")
    return cleaned


def _git_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except Exception:
        return "unknown"


def _machine_info() -> dict[str, Any]:
    ram_gb: float | None = None
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            ram_gb = round(stat.ullTotalPhys / (1024**3), 2)
        else:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            ram_gb = round((pages * page_size) / (1024**3), 2)
    except Exception:
        ram_gb = None

    return {
        "os": platform.platform(),
        "python_version": platform.python_version(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu_count": os.cpu_count(),
        "ram_gb": ram_gb,
    }


class DeterministicOfflineEmbeddings(Embeddings):
    """Lightweight deterministic char-trigram embeddings for `--offline-smoke` only."""

    DIM = 64

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.DIM
        norm_text = f" {text.casefold().strip()} "
        if len(norm_text) < 3:
            vec[0] = 1.0
            return vec
        for i in range(len(norm_text) - 2):
            trigram = norm_text[i : i + 3]
            digest = hashlib.md5(trigram.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:2], "little") % self.DIM
            vec[bucket] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class LexicalOfflineReranker:
    """Deterministic lexical overlap reranker used only with `--offline-smoke`."""

    def rerank(
        self,
        query: str,
        documents: list[Document],
        *,
        top_k: int | None = None,
        relevance_threshold: float | None = None,
    ) -> list[Document]:
        q_tokens = set(query.casefold().split())
        scored: list[tuple[float, int, Document]] = []
        for idx, doc in enumerate(documents):
            d_tokens = set(doc.page_content.casefold().split())
            score = len(q_tokens & d_tokens) / max(1, len(q_tokens))
            scored.append((score, -idx, doc))
        scored.sort(reverse=True)
        limit = top_k if top_k is not None else len(documents)
        return [doc for _, _, doc in scored[:limit]]


class RateLimitedCachedEmbeddings(Embeddings):
    """Wraps an Embeddings provider with 429 retry/backoff and within-run query vector reuse.

    Using the exact same embedding vector for an identical query across
    `dense_only`, `hybrid_rrf`, and `hybrid_rrf_rerank` avoids tripling free-tier
    API quota usage while preserving identical retrieval inputs.
    """

    def __init__(
        self,
        inner: Embeddings,
        *,
        batch_size: int = 20,
        min_interval_seconds: float = 0.7,
        max_retries: int = 6,
    ) -> None:
        self._inner = inner
        self._batch_size = max(1, batch_size)
        self._min_interval = max(0.0, min_interval_seconds)
        self._max_retries = max(1, max_retries)
        self._last_call = 0.0
        self._query_cache: dict[str, list[float]] = {}

    def _pace(self, weight: int = 1) -> None:
        if self._min_interval <= 0:
            return
        needed = self._min_interval * weight
        elapsed = time.monotonic() - self._last_call
        if elapsed < needed:
            time.sleep(needed - elapsed)

    def _call_with_retry(self, fn: Any, weight: int = 1) -> Any:
        delay = 15.0
        for attempt in range(self._max_retries):
            self._pace(weight=weight)
            try:
                result = fn()
                self._last_call = time.monotonic()
                return result
            except Exception as exc:
                msg = str(exc)
                is_rate_limit = ("429" in msg or "RESOURCE_EXHAUSTED" in msg)
                is_transient = is_rate_limit or any(
                    tok in msg for tok in ("503", "502", "504", "500", "UNAVAILABLE", "DEADLINE_EXCEEDED", "timed out")
                )
                if not is_transient:
                    raise
                if attempt == self._max_retries - 1:
                    raise
                wait_sec = delay if is_rate_limit else min(delay, 5.0 * (attempt + 1))
                for token in ("retryDelay': '", "retry in "):
                    if token in msg:
                        tail = msg.split(token, 1)[1]
                        num_str = "".join(ch for ch in tail[:10] if ch.isdigit() or ch == ".")
                        if num_str:
                            try:
                                wait_sec = max(wait_sec, float(num_str) + 2.0)
                            except ValueError:
                                pass
                        break
                kind = "rate-limit 429" if is_rate_limit else "transient 5xx/network"
                print(f"[{kind}] sleeping {wait_sec:.1f}s before retry {attempt + 1}/{self._max_retries}...")
                time.sleep(wait_sec)
                delay = min(65.0, delay * 1.5)
        raise RuntimeError("Unreachable retry loop")

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            batch_vecs = self._call_with_retry(
                lambda b=batch: self._inner.embed_documents(b),
                weight=len(batch),
            )
            vectors.extend(batch_vecs)
        return vectors

    def embed_query(self, text: str) -> list[float]:
        if text in self._query_cache:
            return self._query_cache[text]
        vec = self._call_with_retry(lambda: self._inner.embed_query(text), weight=1)
        self._query_cache[text] = vec
        return vec


def _load_golden_rows(path: Path, split: str) -> list[dict[str, Any]]:
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if split == "all":
        return rows
    return [row for row in rows if row["split"] == split]


def _collect_corpus_manifest(all_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build deterministic document/version identities for every corpus file."""
    doc_paths: set[str] = set()
    for row in all_rows:
        for item in row.get("gold_source_docs", []):
            doc_paths.add(item["doc"])
        for sup in row.get("superseded_docs", []):
            doc_paths.add(sup)

    manifest: list[dict[str, Any]] = []
    for rel_path in sorted(doc_paths):
        abs_path = REPO_ROOT / rel_path
        digest = hashlib.sha256(abs_path.read_bytes()).hexdigest()
        if rel_path in {VERSIONED_ACTIVE_REL, VERSIONED_SUPERSEDED_REL}:
            document_id = str(uuid5(NAMESPACE_URL, VERSIONED_GROUP_KEY))
            is_active = rel_path == VERSIONED_ACTIVE_REL
        else:
            document_id = str(uuid5(NAMESPACE_URL, f"eval-doc:{rel_path}"))
            is_active = True
        version_id = str(uuid5(NAMESPACE_URL, f"{document_id}:{digest}"))
        manifest.append(
            {
                "rel_path": rel_path,
                "file_name": abs_path.name,
                "abs_path": abs_path,
                "document_id": document_id,
                "version_id": version_id,
                "is_active": is_active,
            }
        )
    return manifest


def _index_corpus(
    vector_index: Any,
    embeddings: Embeddings,
    manifest: list[dict[str, Any]],
) -> tuple[tuple[str, ...], dict[str, str], list[dict[str, Any]]]:
    """Index all corpus docs (including superseded v1 + active v2) into eval collection."""
    active_version_ids: list[str] = []
    version_to_rel_path: dict[str, str] = {}
    indexed_summary: list[dict[str, Any]] = []

    seen_doc_deletes: set[str] = set()
    for entry in manifest:
        doc_id = entry["document_id"]
        if doc_id not in seen_doc_deletes:
            vector_index.delete(VectorFilter(document_id=doc_id))
            seen_doc_deletes.add(doc_id)

    for entry in manifest:
        abs_path: Path = entry["abs_path"]
        chunks = parse_and_split(
            lambda p=abs_path: p.open("rb"),
            suffix=abs_path.suffix.lower(),
            loader=load_document,
            splitter=split_documents,
        )
        vectors = embed_chunks(chunks, embeddings)
        records = build_vector_records(
            document_id=entry["document_id"],
            version_id=entry["version_id"],
            file_name=entry["file_name"],
            chunks=chunks,
            vectors=vectors,
        )
        vector_index.upsert(records)
        version_to_rel_path[entry["version_id"]] = entry["rel_path"]
        if entry["is_active"]:
            active_version_ids.append(entry["version_id"])
        indexed_summary.append(
            {
                "rel_path": entry["rel_path"],
                "document_id": entry["document_id"],
                "version_id": entry["version_id"],
                "is_active": entry["is_active"],
                "num_chunks": len(records),
            }
        )

    return tuple(active_version_ids), version_to_rel_path, indexed_summary


def _doc_key_from_chunk(doc: Document, version_to_rel_path: dict[str, str]) -> str:
    vid = doc.metadata.get("version_id")
    if isinstance(vid, str) and vid in version_to_rel_path:
        return version_to_rel_path[vid]
    return str(doc.metadata.get("file_name") or doc.metadata.get("source") or "unknown")


def _score_query_retrieval(
    retrieved_docs: list[Document],
    gold_docs: list[str],
    superseded_docs: list[str],
    version_to_rel_path: dict[str, str],
) -> dict[str, Any]:
    gold_set = set(gold_docs)
    superseded_set = set(superseded_docs)

    retrieved_paths = [_doc_key_from_chunk(d, version_to_rel_path) for d in retrieved_docs]
    top5_paths = retrieved_paths[:5]
    top15_paths = retrieved_paths[:15]

    hit_at_5 = int(any(path in gold_set for path in top5_paths))
    hit_at_15 = int(any(path in gold_set for path in top15_paths))
    recall_at_5 = len(set(top5_paths) & gold_set) / len(gold_set) if gold_set else 0.0

    mrr_at_5 = 0.0
    for rank, path in enumerate(top5_paths, start=1):
        if path in gold_set:
            mrr_at_5 = 1.0 / rank
            break

    superseded_leaks = sum(1 for path in top5_paths if path in superseded_set)

    return {
        "hit_at_5": hit_at_5,
        "hit_at_15": hit_at_15,
        "recall_at_5": round(recall_at_5, 4),
        "mrr_at_5": round(mrr_at_5, 4),
        "superseded_leaks": superseded_leaks,
        "retrieved_top5": top5_paths,
    }


def _aggregate_metrics(case_scores: list[dict[str, Any]], *, include_hit15: bool) -> dict[str, Any]:
    n = len(case_scores)
    if n == 0:
        return {"n": 0}
    hits5 = sum(item["hit_at_5"] for item in case_scores)
    out: dict[str, Any] = {
        "n": n,
        "hit_at_5": round(hits5 / n, 4),
        "hit_at_5_hits": hits5,
        "hit_at_5_wilson_ci_95": wilson_ci(hits5, n),
        "recall_at_5": round(statistics.fmean(item["recall_at_5"] for item in case_scores), 4),
        "mrr_at_5": round(statistics.fmean(item["mrr_at_5"] for item in case_scores), 4),
    }
    if include_hit15:
        hits15 = sum(item["hit_at_15"] for item in case_scores)
        out["hit_at_15"] = round(hits15 / n, 4)
        out["hit_at_15_hits"] = hits15
        out["hit_at_15_wilson_ci_95"] = wilson_ci(hits15, n)
    return out


def run_ablation(
    *,
    golden_path: Path = DEFAULT_GOLDEN_SET,
    split: str = "test",
    collection_name: str = DEFAULT_EVAL_COLLECTION,
    no_reindex: bool = False,
    reranker_provider: str = "flashrank",
    sparse_backend: str = "legacy_match_text",
    include_multilingual_rerank: bool = False,
    offline_smoke: bool = False,
    results_dir: Path = DEFAULT_RESULTS_DIR,
    tag: str | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    """Execute the 4-config retrieval ablation and write JSON + Markdown artifacts."""
    require_frozen = (split == "test" and not offline_smoke)
    validation = validate_golden_set(golden_path, require_frozen=require_frozen)
    if not validation["ok"]:
        raise RuntimeError(
            "Golden set validation failed:\n" + "\n".join(validation["errors"])
        )

    safe_collection = validate_eval_collection(collection_name)
    all_rows = _load_golden_rows(golden_path, "all")
    eval_rows = _load_golden_rows(golden_path, split)
    in_scope_rows = [row for row in eval_rows if not row["should_refuse"]]
    manifest_rows = list(all_rows)
    if DEFAULT_GOLDEN_SET.is_file() and golden_path.resolve() != DEFAULT_GOLDEN_SET.resolve():
        manifest_rows.extend(_load_golden_rows(DEFAULT_GOLDEN_SET, "all"))
    manifest = _collect_corpus_manifest(manifest_rows)

    connection = None
    if offline_smoke:
        from qdrant_client import QdrantClient
        from app.infrastructure.qdrant_vector_index import QdrantVectorIndex

        qdrant_client = QdrantClient(":memory:")
        vector_index = QdrantVectorIndex(qdrant_client, safe_collection, sparse_backend=sparse_backend)
        embeddings: Embeddings = DeterministicOfflineEmbeddings()
        reranker = LexicalOfflineReranker()
        multi_reranker: Any = LexicalOfflineReranker()
        reranker_model_name = "lexical_offline_smoke"
        multi_reranker_model_name = "lexical_offline_smoke_multi"
        embedding_model_name = "deterministic_trigram_64d_offline"
    else:
        from app.infrastructure.qdrant import QdrantConnection
        from app.infrastructure.qdrant_vector_index import QdrantVectorIndex
        from app.rag.embeddings import get_embeddings

        connection = QdrantConnection()
        status = connection.connect()
        if not status.ok or connection.client is None:
            raise RuntimeError(f"Qdrant connection failed: {status.code} ({status.message})")
        qdrant_client = connection.client
        vector_index = QdrantVectorIndex(qdrant_client, safe_collection, sparse_backend=sparse_backend)
        embeddings = RateLimitedCachedEmbeddings(get_embeddings())
        reranker = get_reranker(enabled=True, provider=reranker_provider)
        reranker_model_name = settings.reranker_model if reranker_provider == "flashrank" else "rerank-v3.5"
        multi_reranker_model_name = "ms-marco-MultiBERT-L-12"
        multi_reranker = (
            get_reranker(enabled=True, provider="flashrank", model=multi_reranker_model_name)
            if include_multilingual_rerank
            else None
        )
        embedding_model_name = settings.embedding_model

    try:
        if no_reindex and not offline_smoke:
            active_version_ids = tuple(e["version_id"] for e in manifest if e["is_active"])
            version_to_rel_path = {e["version_id"]: e["rel_path"] for e in manifest}
            indexed_summary = [
                {
                    "rel_path": e["rel_path"],
                    "document_id": e["document_id"],
                    "version_id": e["version_id"],
                    "is_active": e["is_active"],
                    "num_chunks": vector_index.count(VectorFilter(version_id=e["version_id"])),
                }
                for e in manifest
            ]
            if any(item["num_chunks"] <= 0 for item in indexed_summary):
                raise RuntimeError("Eval collection missing indexed chunks for --no-reindex; re-run without --no-reindex.")
        else:
            active_version_ids, version_to_rel_path, indexed_summary = _index_corpus(
                vector_index, embeddings, manifest
            )

        configs: list[dict[str, Any]] = [
            {"key": "dense_only", "mode": "dense", "candidate_k": 5, "use_rerank": False, "reranker_obj": None},
            {"key": "sparse_only", "mode": "sparse", "candidate_k": 5, "use_rerank": False, "reranker_obj": None},
            {"key": "hybrid_rrf", "mode": "hybrid", "candidate_k": 5, "use_rerank": False, "reranker_obj": None},
            {"key": "hybrid_rrf_rerank", "mode": "hybrid", "candidate_k": 15, "use_rerank": True, "reranker_obj": reranker},
        ]
        if include_multilingual_rerank:
            configs.append(
                {
                    "key": "hybrid_rrf_rerank_multi",
                    "mode": "hybrid",
                    "candidate_k": 15,
                    "use_rerank": True,
                    "reranker_obj": multi_reranker,
                }
            )

        config_reports: dict[str, Any] = {}
        for cfg in configs:
            mode: RetrievalMode = cfg["mode"]
            retriever = get_retriever(
                vector_index=vector_index,
                embeddings=None if mode == "sparse" else embeddings,
                active_version_ids=active_version_ids,
                top_k=cfg["candidate_k"],
                retrieval_mode=mode,
            )

            case_results: list[dict[str, Any]] = []
            by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
            by_language: dict[str, list[dict[str, Any]]] = defaultdict(list)
            by_cue_type: dict[str, list[dict[str, Any]]] = defaultdict(list)

            for row in in_scope_rows:
                candidates = retriever.invoke(row["question"])
                if cfg["use_rerank"]:
                    pre_rerank_docs = list(candidates)
                    active_reranker = cfg["reranker_obj"]
                    final_docs = active_reranker.rerank(
                        row["question"],
                        pre_rerank_docs,
                        top_k=5,
                        relevance_threshold=settings.reranker_relevance_threshold,
                    )
                    hit15_score = _score_query_retrieval(
                        pre_rerank_docs,
                        [d["doc"] for d in row["gold_source_docs"]],
                        row.get("superseded_docs", []),
                        version_to_rel_path,
                    )["hit_at_15"]
                else:
                    final_docs = list(candidates[:5])
                    hit15_score = None

                scored = _score_query_retrieval(
                    final_docs,
                    [d["doc"] for d in row["gold_source_docs"]],
                    row.get("superseded_docs", []),
                    version_to_rel_path,
                )
                if hit15_score is not None:
                    scored["hit_at_15"] = hit15_score

                entry = {
                    "id": row["id"],
                    "category": row["category"],
                    "language": row["language"],
                    "cue_type": row.get("cue_type"),
                    "is_decoy": row["is_decoy"],
                    "gold_docs": [d["doc"] for d in row["gold_source_docs"]],
                    "top5_snippets": [d.page_content[:140] for d in final_docs[:5]],
                    **scored,
                }
                case_results.append(entry)
                by_category[row["category"]].append(entry)
                by_language[row["language"]].append(entry)
                if row.get("cue_type"):
                    by_cue_type[str(row["cue_type"])].append(entry)

            version_leaks = sum(
                c["superseded_leaks"] for c in case_results if c["category"] == "document_version"
            )
            config_reports[cfg["key"]] = {
                "retrieval_mode": mode,
                "candidate_top_k": cfg["candidate_k"],
                "final_top_k": 5,
                "reranker_enabled": cfg["use_rerank"],
                "overall": _aggregate_metrics(case_results, include_hit15=cfg["use_rerank"]),
                "by_category": {
                    cat: _aggregate_metrics(items, include_hit15=cfg["use_rerank"])
                    for cat, items in sorted(by_category.items())
                },
                "by_language": {
                    lang: _aggregate_metrics(items, include_hit15=cfg["use_rerank"])
                    for lang, items in sorted(by_language.items())
                },
                "by_cue_type": {
                    cue: _aggregate_metrics(items, include_hit15=cfg["use_rerank"])
                    for cue, items in sorted(by_cue_type.items())
                },
                "document_version_superseded_leaks": version_leaks,
                "cases": case_results,
            }
    finally:
        if connection is not None:
            connection.close()

    timestamp = datetime.now(timezone.utc)
    stamp = timestamp.strftime("%Y%m%d_%H%M%S")
    valid_for_cv = bool(not offline_smoke and split == "test" and validation["needs_human_review_count"] == 0)

    report = {
        "task": "task_2_retrieval_ablation",
        "timestamp_utc": timestamp.isoformat(),
        "git_commit": _git_commit(),
        "dataset": golden_path.resolve().relative_to(REPO_ROOT).as_posix(),
        "tag": tag,
        "split": split,
        "in_scope_evaluated": len(in_scope_rows),
        "out_of_scope_excluded": len(eval_rows) - len(in_scope_rows),
        "offline_smoke": offline_smoke,
        "valid_for_cv": valid_for_cv,
        "seed": 42,
        "models": {
            "embedding_provider": settings.embedding_provider if not offline_smoke else "offline_trigram",
            "embedding_model": embedding_model_name,
            "reranker_provider": reranker_provider if not offline_smoke else "lexical_offline",
            "reranker_model": reranker_model_name,
            "multilingual_reranker_model": multi_reranker_model_name if include_multilingual_rerank else None,
        },
        "config": {
            "qdrant_collection": safe_collection,
            "sparse_backend": sparse_backend,
            "chunk_size": settings.chunk_size,
            "chunk_overlap": settings.chunk_overlap,
            "hybrid_rrf_k": settings.hybrid_rrf_k,
            "reranker_candidate_top_k": 15,
            "top_k": 5,
            "query_rewrite_enabled": settings.query_rewrite_enabled,
        },
        "machine_info": _machine_info(),
        "corpus_indexed": indexed_summary,
        "configs": config_reports,
    }

    results_dir.mkdir(parents=True, exist_ok=True)
    prefix = "retrieval_ablation_offline_smoke" if offline_smoke else "retrieval_ablation"
    if tag:
        prefix = f"{prefix}_{tag}"
    json_path = results_dir / f"{prefix}_{stamp}.json"
    md_path = results_dir / f"{prefix}_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    return report, json_path, md_path


def _render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Retrieval Ablation Report",
        "",
        f"- **Generated (UTC)**: `{report['timestamp_utc']}`",
        f"- **Git Commit**: `{report['git_commit']}`",
        f"- **Split**: `{report['split']}` (`n={report['in_scope_evaluated']}` in-scope queries)",
        f"- **Valid for CV**: `{report['valid_for_cv']}` (`offline_smoke={report['offline_smoke']}`)",
        f"- **Collection**: `{report['config']['qdrant_collection']}` | **Embedding**: `{report['models']['embedding_model']}` | **Reranker**: `{report['models']['reranker_model']}`",
        "",
        "## Overall Retrieval Metrics",
        "",
        "| Config | n | Hit@5 (95% Wilson CI) | Hit@15 (pre-rerank) | Recall@5 | MRR@5 | Stale v1 Leaks |",
        "| :--- | ---: | :--- | :--- | ---: | ---: | ---: |",
    ]
    for key, data in report["configs"].items():
        ov = data["overall"]
        ci = ov.get("hit_at_5_wilson_ci_95")
        ci_str = f"[{ci[0]*100:.1f}%, {ci[1]*100:.1f}%]" if ci else "-"
        hit15_str = (
            f"{ov['hit_at_15']*100:.1f}% ({ov['hit_at_15_hits']}/{ov['n']})"
            if "hit_at_15" in ov
            else "—"
        )
        lines.append(
            f"| `{key}` | {ov['n']} | {ov['hit_at_5']*100:.1f}% ({ov['hit_at_5_hits']}/{ov['n']}) {ci_str} | "
            f"{hit15_str} | {ov['recall_at_5']:.4f} | {ov['mrr_at_5']:.4f} | {data['document_version_superseded_leaks']} |"
        )

    cfg_keys = list(report["configs"].keys())
    header_cols = " | ".join(f"`{k}`" for k in cfg_keys)
    sep_cols = " | ".join(":---" for _ in cfg_keys)

    lines.extend(["", "## Breakdown by Category (Hit@5 / MRR@5)", ""])
    lines.append(f"| Category | {header_cols} |")
    lines.append(f"| :--- | {sep_cols} |")
    categories = sorted(next(iter(report["configs"].values()))["by_category"].keys())
    for cat in categories:
        cells = []
        for cfg_key in cfg_keys:
            c = report["configs"][cfg_key]["by_category"].get(cat, {"n": 0, "hit_at_5": 0.0, "mrr_at_5": 0.0})
            cells.append(f"{c['hit_at_5']*100:.1f}% / {c['mrr_at_5']:.3f} (n={c['n']})")
        lines.append(f"| `{cat}` | " + " | ".join(cells) + " |")

    lines.extend(["", "## Breakdown by Language (Hit@5 / MRR@5)", ""])
    lines.append(f"| Language | {header_cols} |")
    lines.append(f"| :--- | {sep_cols} |")
    languages = sorted(next(iter(report["configs"].values()))["by_language"].keys())
    for lang in languages:
        cells = []
        for cfg_key in cfg_keys:
            l_data = report["configs"][cfg_key]["by_language"].get(lang, {"n": 0, "hit_at_5": 0.0, "mrr_at_5": 0.0})
            cells.append(f"{l_data['hit_at_5']*100:.1f}% / {l_data['mrr_at_5']:.3f} (n={l_data['n']})")
        lines.append(f"| `{lang}` | " + " | ".join(cells) + " |")

    cue_types = sorted(next(iter(report["configs"].values())).get("by_cue_type", {}).keys())
    if cue_types:
        lines.extend(["", "## Breakdown by Cue Type (Hit@5 / MRR@5)", ""])
        lines.append(f"| Cue Type | {header_cols} |")
        lines.append(f"| :--- | {sep_cols} |")
        for cue in cue_types:
            cells = []
            for cfg_key in cfg_keys:
                c_data = report["configs"][cfg_key].get("by_cue_type", {}).get(cue, {"n": 0, "hit_at_5": 0.0, "mrr_at_5": 0.0})
                cells.append(f"{c_data['hit_at_5']*100:.1f}% / {c_data['mrr_at_5']:.3f} (n={c_data['n']})")
            lines.append(f"| `{cue}` | " + " | ".join(cells) + " |")

    lines.extend(["", "## Failure Cases by Config", ""])
    for cfg_key, data in report["configs"].items():
        misses = [c for c in data["cases"] if c["hit_at_5"] == 0]
        lines.append(f"- **`{cfg_key}`**: {len(misses)}/{data['overall']['n']} misses at Hit@5"
                     + (f" ({', '.join(m['id'] for m in misses[:10])}{'...' if len(misses) > 10 else ''})" if misses else ""))
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Task 2 Retrieval Ablation.")
    parser.add_argument("--golden-set", type=Path, default=DEFAULT_GOLDEN_SET)
    parser.add_argument("--split", choices=("dev", "test", "all"), default="test")
    parser.add_argument("--collection", type=str, default=DEFAULT_EVAL_COLLECTION)
    parser.add_argument("--no-reindex", action="store_true")
    parser.add_argument("--reranker-provider", choices=("flashrank", "cohere"), default="flashrank")
    parser.add_argument(
        "--sparse-backend",
        choices=("legacy_match_text", "qdrant_bm25"),
        default="legacy_match_text",
    )
    parser.add_argument(
        "--include-multilingual-rerank",
        action="store_true",
        help="Also evaluate 5th config using FlashRank ms-marco-MultiBERT-L-12.",
    )
    parser.add_argument("--offline-smoke", action="store_true")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--tag", type=str, default=None, help="Optional filename tag (e.g. v2_baseline).")
    args = parser.parse_args()

    report, json_path, md_path = run_ablation(
        golden_path=args.golden_set,
        split=args.split,
        collection_name=args.collection,
        no_reindex=args.no_reindex,
        reranker_provider=args.reranker_provider,
        sparse_backend=args.sparse_backend,
        include_multilingual_rerank=args.include_multilingual_rerank,
        offline_smoke=args.offline_smoke,
        results_dir=args.results_dir,
        tag=args.tag,
    )
    print(f"Wrote JSON: {json_path}")
    print(f"Wrote MD:   {md_path}")
    for key, data in report["configs"].items():
        ov = data["overall"]
        print(
            f"  {key:18s}: Hit@5={ov['hit_at_5']:.4f} ({ov['hit_at_5_hits']}/{ov['n']}) "
            f"Recall@5={ov['recall_at_5']:.4f} MRR@5={ov['mrr_at_5']:.4f}"
        )


if __name__ == "__main__":
    main()
