"""Task 3: End-to-End Answer Quality Evaluation & Human-Judge Calibration.

Evaluates the production RAG pipeline on the frozen `test` split of `eval/golden_set.jsonl`:
- Uses generator LLM (`settings.llm_model`, e.g., `openai/gpt-oss-120b`) via Groq.
- Uses a DIFFERENT Judge LLM (`JUDGE_LLM_MODEL`, e.g., `gemini-2.5-flash`) at `temperature=0.0`
  with versioned prompts in `eval/judge_prompts/`.
- Separately measures:
  - In-scope (`should_refuse=false`): Correctness, Faithfulness, False Refusal Rate (overall & decoys)
  - Out-of-scope (`should_refuse=true`): Correct Refusal Rate
  - Judge failures recorded explicitly as `null` (`judge_errors`), never backfilled with heuristics.
- Exports a blind stratified sample (18 cases) to `eval/manual_review_template.csv` for owner
  grading, and supports `--calibrate` to compute percent agreement and Cohen's kappa.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

from dotenv import dotenv_values
from langchain_core.documents import Document
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
EVAL_DIR = REPO_ROOT / "eval"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from app.chat.pipeline import generate_prepared_answer, prepare_rag_request_from_components  # noqa: E402
from app.rag.llm import get_llm  # noqa: E402
from app.rag.reranker import PassThroughReranker  # noqa: E402
from app.rag.retriever import get_retriever  # noqa: E402
from app.shared.config import settings  # noqa: E402
from eval.run_retrieval_ablation import (  # noqa: E402
    DEFAULT_EVAL_COLLECTION,
    DeterministicOfflineEmbeddings,
    RateLimitedCachedEmbeddings,
    _collect_corpus_manifest,
    _git_commit,
    _index_corpus,
    _load_golden_rows,
    _machine_info,
    validate_eval_collection,
    wilson_ci,
)
from eval.validate_golden_set import DEFAULT_GOLDEN_SET, validate_golden_set  # noqa: E402


PROMPTS_DIR = EVAL_DIR / "judge_prompts"
DEFAULT_RESULTS_DIR = EVAL_DIR / "results"
DEFAULT_MANUAL_CSV = EVAL_DIR / "manual_review_template.csv"


def _load_judge_config(judge_model_override: str | None = None) -> dict[str, str]:
    file_env = dotenv_values(REPO_ROOT / ".env")
    judge_model = (
        judge_model_override
        or os.environ.get("JUDGE_LLM_MODEL")
        or file_env.get("JUDGE_LLM_MODEL")
        or ""
    ).strip()
    judge_api_key = (os.environ.get("JUDGE_API_KEY") or file_env.get("JUDGE_API_KEY") or "").strip()
    judge_base_url = (os.environ.get("JUDGE_BASE_URL") or file_env.get("JUDGE_BASE_URL") or "").strip()
    if not judge_model or not judge_api_key:
        raise RuntimeError("Missing JUDGE_LLM_MODEL or JUDGE_API_KEY in environment / .env.")
    if judge_model == settings.llm_model:
        raise RuntimeError(
            f"Evaluation integrity violation: Judge model ({judge_model}) must differ from generator ({settings.llm_model})."
        )
    return {
        "model": judge_model,
        "api_key": judge_api_key,
        "base_url": judge_base_url,
    }


def _build_judge_llm(cfg: dict[str, str]) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    kwargs: dict[str, Any] = {
        "model": cfg["model"],
        "api_key": cfg["api_key"],
        "temperature": 0.0,
        "timeout": 60.0,
        "max_retries": 2,
    }
    if cfg["base_url"]:
        kwargs["base_url"] = cfg["base_url"].rstrip("/")
    return ChatOpenAI(**kwargs)


def _extract_json_dict(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError(f"Judge output missing JSON object: {text[:120]}")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Judge JSON root must be an object.")
    return parsed


def _text_from_message(msg: Any) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in content
            if isinstance(part, str) or isinstance(part, dict)
        )
    return str(content)


async def _invoke_with_backoff(fn: Any, *, min_delay: float = 0.0, max_retries: int = 5) -> Any:
    if min_delay > 0:
        await asyncio.sleep(min_delay)
    backoff = 10.0
    for attempt in range(max_retries):
        try:
            return await fn()
        except Exception as exc:
            msg = str(exc)
            is_transient = any(
                tok in msg
                for tok in ("429", "RESOURCE_EXHAUSTED", "503", "502", "504", "500", "UNAVAILABLE", "DEADLINE_EXCEEDED", "timed out")
            )
            if not is_transient or attempt == max_retries - 1:
                raise
            wait_sec = backoff
            if "retry in " in msg:
                tail = msg.split("retry in ", 1)[1]
                num_str = "".join(ch for ch in tail[:10] if ch.isdigit() or ch == ".")
                if num_str:
                    try:
                        wait_sec = max(wait_sec, float(num_str) + 2.0)
                    except ValueError:
                        pass
            print(f"[backoff] transient provider error; sleeping {wait_sec:.1f}s (retry {attempt + 1}/{max_retries})...")
            await asyncio.sleep(wait_sec)
            backoff = min(60.0, backoff * 1.5)
    raise RuntimeError("Unreachable")


class OfflineSmokeGeneratorLLM:
    """Deterministic generator stub used exclusively in `--offline-smoke`."""

    def invoke(self, prompt_value: Any) -> AIMessage:
        return AIMessage(content="Offline smoke answer.")

    async def ainvoke(self, prompt_value: Any) -> AIMessage:
        text = prompt_value.to_string() if hasattr(prompt_value, "to_string") else str(prompt_value)
        if "Thủ đô" in text or "Giá vàng" in text or "thai sản" in text or "EKS" in text or "HNSW" in text or "Tổng giám đốc" in text:
            ans = "Không tìm thấy thông tin trong tài liệu."
        else:
            ans = "Thông tin được trích xuất từ tài liệu trong ngữ cảnh [1]."
        return AIMessage(content=ans, usage_metadata={"input_tokens": 50, "output_tokens": 15, "total_tokens": 65})


class OfflineSmokeJudgeLLM:
    """Deterministic judge stub used exclusively in `--offline-smoke`."""

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        sys_txt = str(messages[0].content)
        human_txt = str(messages[1].content)
        if "refusal classifier" in sys_txt:
            refused = "Không tìm thấy thông tin" in human_txt
            return AIMessage(content=json.dumps({"refused": refused, "answered_from_external_knowledge": False, "reason": "offline_smoke"}))
        if "faithfulness judge" in sys_txt:
            return AIMessage(content=json.dumps({"faithful": True, "unsupported_claims": [], "reason": "offline_smoke"}))
        return AIMessage(content=json.dumps({"correct": True, "covered_key_points": [], "missing_key_points": [], "reason": "offline_smoke"}))


async def _judge_one_dimension(
    judge_llm: Any,
    system_prompt: str,
    user_prompt: str,
    *,
    required_bool_key: str,
    min_delay: float,
) -> tuple[dict[str, Any] | None, str | None]:
    last_err: str | None = None
    for attempt in range(2):
        try:
            resp = await _invoke_with_backoff(
                lambda: judge_llm.ainvoke(
                    [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
                ),
                min_delay=min_delay if attempt == 0 else 2.0,
            )
            parsed = _extract_json_dict(_text_from_message(resp))
            if not isinstance(parsed.get(required_bool_key), bool):
                raise ValueError(f"Key '{required_bool_key}' missing or not boolean in {parsed}")
            return parsed, None
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
    return None, last_err


def _select_manual_review_sample(case_records: list[dict[str, Any]], target_size: int = 18) -> list[dict[str, Any]]:
    """Deterministically select 15-20 stratified cases for blind human calibration."""
    oos = [c for c in case_records if c["should_refuse"]]
    decoys = [c for c in case_records if not c["should_refuse"] and c["is_decoy"]]
    others = [c for c in case_records if not c["should_refuse"] and not c["is_decoy"]]

    selected: list[dict[str, Any]] = []
    selected.extend(oos[:5])
    selected.extend(decoys[:6])

    # Pick diverse categories from remaining in-scope non-decoy cases
    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in others:
        by_cat[item["category"]].append(item)
    while len(selected) < target_size and any(by_cat.values()):
        for cat in sorted(by_cat.keys()):
            if by_cat[cat] and len(selected) < target_size:
                selected.append(by_cat[cat].pop(0))
    return selected


def _write_manual_review_csv(samples: list[dict[str, Any]], csv_path: Path) -> None:
    """Export blind manual grading CSV (zero judge labels included)."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "id",
        "category",
        "is_decoy",
        "should_refuse",
        "question",
        "key_points",
        "retrieved_context_summary",
        "model_answer",
        "human_correct",
        "human_faithful",
        "human_refused",
        "notes",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in samples:
            writer.writerow(
                {
                    "id": item["id"],
                    "category": item["category"],
                    "is_decoy": item["is_decoy"],
                    "should_refuse": item["should_refuse"],
                    "question": item["question"],
                    "key_points": " | ".join(item["key_points"]),
                    "retrieved_context_summary": item["retrieved_context_preview"],
                    "model_answer": item["answer"],
                    "human_correct": "",
                    "human_faithful": "",
                    "human_refused": "",
                    "notes": "",
                }
            )


def _rate_with_ci(items: list[bool | None]) -> dict[str, Any]:
    valid = [x for x in items if x is not None]
    n = len(valid)
    if n == 0:
        return {"n": 0, "count": 0, "rate": None, "wilson_ci_95": None}
    count = sum(1 for x in valid if x)
    return {
        "n": n,
        "count": count,
        "rate": round(count / n, 4),
        "wilson_ci_95": wilson_ci(count, n),
    }


def _parse_bool_cell(val: str) -> bool | None:
    cleaned = (val or "").strip().lower()
    if cleaned in {"true", "1", "yes", "y"}:
        return True
    if cleaned in {"false", "0", "no", "n"}:
        return False
    return None


def compute_cohen_kappa(pairs: list[tuple[bool, bool]]) -> dict[str, Any]:
    """Compute percent agreement and Cohen's kappa over paired binary judgments."""
    n = len(pairs)
    if n == 0:
        return {"n": 0, "percent_agreement": None, "cohen_kappa": None}
    agree = sum(1 for a, b in pairs if a == b)
    p_o = agree / n
    a_true = sum(1 for a, _ in pairs if a) / n
    b_true = sum(1 for _, b in pairs if b) / n
    p_e = (a_true * b_true) + ((1.0 - a_true) * (1.0 - b_true))
    if abs(1.0 - p_e) < 1e-12:
        kappa = 1.0 if abs(p_o - 1.0) < 1e-12 else 0.0
    else:
        kappa = (p_o - p_e) / (1.0 - p_e)
    return {
        "n": n,
        "agreements": agree,
        "percent_agreement": round(p_o, 4),
        "cohen_kappa": round(kappa, 4),
    }


def _rel_or_str(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def run_calibration(results_json: Path, csv_path: Path) -> dict[str, Any]:
    """Compare human grades in CSV against judge verdicts stored in results JSON."""
    report = json.loads(results_json.read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in report["cases"]}

    pairs_correct: list[tuple[bool, bool]] = []
    pairs_faithful: list[tuple[bool, bool]] = []
    pairs_refused: list[tuple[bool, bool]] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            qid = row["id"].strip()
            case = by_id.get(qid)
            if case is None:
                continue
            h_corr = _parse_bool_cell(row.get("human_correct", ""))
            h_faith = _parse_bool_cell(row.get("human_faithful", ""))
            h_ref = _parse_bool_cell(row.get("human_refused", ""))

            j_corr = case.get("judge_correct")
            j_faith = case.get("judge_faithful")
            j_ref = case.get("judge_refused")

            if h_corr is not None and isinstance(j_corr, bool):
                pairs_correct.append((j_corr, h_corr))
            if h_faith is not None and isinstance(j_faith, bool):
                pairs_faithful.append((j_faith, h_faith))
            if h_ref is not None and isinstance(j_ref, bool):
                pairs_refused.append((j_ref, h_ref))

    calibration = {
        "csv_path": _rel_or_str(csv_path),
        "calibrated_at_utc": datetime.now(timezone.utc).isoformat(),
        "correctness": compute_cohen_kappa(pairs_correct),
        "faithfulness": compute_cohen_kappa(pairs_faithful),
        "refusal": compute_cohen_kappa(pairs_refused),
    }
    report["human_calibration"] = calibration
    results_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path = results_json.with_suffix(".md")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    return calibration


async def run_answer_evaluation(
    *,
    golden_path: Path = DEFAULT_GOLDEN_SET,
    split: str = "test",
    collection_name: str = DEFAULT_EVAL_COLLECTION,
    no_reindex: bool = False,
    judge_model_override: str | None = None,
    retrieval_mode: str = "dense",
    sparse_backend: str = "legacy_match_text",
    reranker_model: str | None = None,
    offline_smoke: bool = False,
    results_dir: Path = DEFAULT_RESULTS_DIR,
    csv_path: Path = DEFAULT_MANUAL_CSV,
    tag: str | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    require_frozen = (split == "test" and not offline_smoke)
    validation = validate_golden_set(golden_path, require_frozen=require_frozen)
    if not validation["ok"]:
        raise RuntimeError("Golden set validation failed:\n" + "\n".join(validation["errors"]))

    safe_collection = validate_eval_collection(collection_name)
    all_rows = _load_golden_rows(golden_path, "all")
    eval_rows = _load_golden_rows(golden_path, split)
    manifest_rows = list(all_rows)
    if DEFAULT_GOLDEN_SET.is_file() and golden_path.resolve() != DEFAULT_GOLDEN_SET.resolve():
        manifest_rows.extend(_load_golden_rows(DEFAULT_GOLDEN_SET, "all"))
    manifest = _collect_corpus_manifest(manifest_rows)

    correctness_prompt = (PROMPTS_DIR / "correctness.txt").read_text(encoding="utf-8")
    faithfulness_prompt = (PROMPTS_DIR / "faithfulness.txt").read_text(encoding="utf-8")
    refusal_prompt = (PROMPTS_DIR / "refusal.txt").read_text(encoding="utf-8")

    connection = None
    if offline_smoke:
        from qdrant_client import QdrantClient
        from app.infrastructure.qdrant_vector_index import QdrantVectorIndex

        vector_index = QdrantVectorIndex(QdrantClient(":memory:"), safe_collection)
        embeddings = DeterministicOfflineEmbeddings()
        generator_llm: Any = OfflineSmokeGeneratorLLM()
        judge_llm: Any = OfflineSmokeJudgeLLM()
        generator_model_name = "offline_smoke_generator"
        judge_model_name = "offline_smoke_judge"
        embedding_model_name = "deterministic_trigram_64d_offline"
        gen_delay = 0.0
        judge_delay = 0.0
    else:
        from app.infrastructure.qdrant import QdrantConnection
        from app.infrastructure.qdrant_vector_index import QdrantVectorIndex
        from app.rag.embeddings import get_embeddings

        judge_cfg = _load_judge_config(judge_model_override)
        connection = QdrantConnection()
        status = connection.connect()
        if not status.ok or connection.client is None:
            raise RuntimeError(f"Qdrant connection failed: {status.code} ({status.message})")
        vector_index = QdrantVectorIndex(
            connection.client,
            safe_collection,
            sparse_backend=sparse_backend,
        )
        embeddings = RateLimitedCachedEmbeddings(get_embeddings())
        generator_llm = get_llm()
        judge_llm = _build_judge_llm(judge_cfg)
        generator_model_name = settings.llm_model
        judge_model_name = judge_cfg["model"]
        embedding_model_name = settings.embedding_model
        gen_delay = 1.2
        judge_delay = 1.2

    try:
        if no_reindex and not offline_smoke:
            active_version_ids = tuple(e["version_id"] for e in manifest if e["is_active"])
            indexed_summary = [
                {
                    "rel_path": e["rel_path"],
                    "version_id": e["version_id"],
                    "is_active": e["is_active"],
                    "num_chunks": vector_index.count({"version_id": e["version_id"]})
                    if False
                    else None,
                }
                for e in manifest
            ]
            from app.rag.vector_index import VectorFilter

            for idx_item in indexed_summary:
                idx_item["num_chunks"] = vector_index.count(
                    VectorFilter(version_id=idx_item["version_id"])
                )
            if any((item["num_chunks"] or 0) <= 0 for item in indexed_summary):
                raise RuntimeError("Missing indexed chunks for --no-reindex; re-run without --no-reindex.")
        else:
            active_version_ids, _, indexed_summary = _index_corpus(
                vector_index, embeddings, manifest
            )

        rerank_active = bool(reranker_model and not offline_smoke)
        retriever = get_retriever(
            vector_index=vector_index,
            embeddings=None if retrieval_mode == "sparse" else embeddings,
            active_version_ids=active_version_ids,
            top_k=15 if rerank_active else 5,
            retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
        )
        if rerank_active:
            from app.rag.reranker import get_reranker

            reranker: Any = get_reranker(enabled=True, provider="flashrank", model=reranker_model)
        else:
            reranker = PassThroughReranker()

        case_records: list[dict[str, Any]] = []
        judge_errors: list[dict[str, Any]] = []

        for idx, row in enumerate(eval_rows, start=1):
            print(f"[{idx}/{len(eval_rows)}] Evaluating {row['id']} ({row['category']})...")
            prepared = await prepare_rag_request_from_components(
                row["question"],
                history_turns=(),
                active_version_ids=active_version_ids,
                retriever=retriever,
                reranker=reranker,
            )

            gen_error: str | None = None
            answer = ""
            usage = None
            try:
                gen_result = await _invoke_with_backoff(
                    lambda p=prepared: generate_prepared_answer(p, llm=generator_llm),
                    min_delay=gen_delay,
                )
                answer = gen_result["answer"]
                usage = gen_result.get("usage")
            except Exception as exc:
                gen_error = f"{type(exc).__name__}: {exc}"

            contexts = list(prepared.budget.chunks) if prepared.budget else []
            context_block = "\n\n---\n\n".join(contexts) if contexts else "(no retrieved context)"

            if gen_error is not None:
                case_records.append(
                    {
                        "id": row["id"],
                        "category": row["category"],
                        "language": row["language"],
                        "is_decoy": row["is_decoy"],
                        "should_refuse": row["should_refuse"],
                        "question": row["question"],
                        "key_points": row["key_points"],
                        "retrieved_sources": [s.get("file_name") for s in prepared.sources],
                        "retrieved_context_preview": context_block[:1200],
                        "answer": "",
                        "generation_error": gen_error,
                        "usage": None,
                        "judge_refused": None,
                        "judge_answered_external": None,
                        "judge_correct": None,
                        "judge_faithful": None,
                        "correct_refusal": None,
                        "false_refusal": None,
                        "judge_error": "skipped_due_to_generation_error",
                    }
                )
                continue

            # 1. Refusal judgment (run on EVERY question for bidirectional evaluation)
            ref_user = (
                f"Question: {row['question']}\n"
                f"Model Answer:\n{answer}"
            )
            ref_parsed, ref_err = await _judge_one_dimension(
                judge_llm,
                refusal_prompt,
                ref_user,
                required_bool_key="refused",
                min_delay=judge_delay,
            )

            judge_refused: bool | None = None
            judge_ext: bool | None = None
            correct_refusal: bool | None = None
            false_refusal: bool | None = None
            if ref_parsed is not None:
                judge_refused = bool(ref_parsed["refused"])
                judge_ext = bool(ref_parsed.get("answered_from_external_knowledge", False))
                if row["should_refuse"]:
                    correct_refusal = bool(judge_refused and not judge_ext)
                else:
                    false_refusal = bool(judge_refused)
            else:
                judge_errors.append({"id": row["id"], "dimension": "refusal", "error": ref_err})

            # 2. Correctness & Faithfulness (for in-scope questions)
            judge_correct: bool | None = None
            judge_faithful: bool | None = None
            corr_reason: str | None = None
            faith_reason: str | None = None

            if not row["should_refuse"]:
                corr_user = (
                    f"Question: {row['question']}\n"
                    f"Key Points:\n" + "\n".join(f"- {kp}" for kp in row["key_points"]) + "\n\n"
                    f"Model Answer:\n{answer}"
                )
                corr_parsed, corr_err = await _judge_one_dimension(
                    judge_llm,
                    correctness_prompt,
                    corr_user,
                    required_bool_key="correct",
                    min_delay=judge_delay,
                )
                if corr_parsed is not None:
                    judge_correct = bool(corr_parsed["correct"])
                    corr_reason = str(corr_parsed.get("reason") or "")
                else:
                    judge_errors.append({"id": row["id"], "dimension": "correctness", "error": corr_err})

                faith_user = (
                    f"Question: {row['question']}\n"
                    f"Retrieved Contexts:\n{context_block}\n\n"
                    f"Model Answer:\n{answer}"
                )
                faith_parsed, faith_err = await _judge_one_dimension(
                    judge_llm,
                    faithfulness_prompt,
                    faith_user,
                    required_bool_key="faithful",
                    min_delay=judge_delay,
                )
                if faith_parsed is not None:
                    judge_faithful = bool(faith_parsed["faithful"])
                    faith_reason = str(faith_parsed.get("reason") or "")
                else:
                    judge_errors.append({"id": row["id"], "dimension": "faithfulness", "error": faith_err})

            case_records.append(
                {
                    "id": row["id"],
                    "category": row["category"],
                    "language": row["language"],
                    "cue_type": row.get("cue_type"),
                    "oos_subtype": row.get("oos_subtype"),
                    "is_decoy": row["is_decoy"],
                    "should_refuse": row["should_refuse"],
                    "question": row["question"],
                    "key_points": row["key_points"],
                    "retrieved_sources": [s.get("file_name") for s in prepared.sources],
                    "retrieved_context_preview": context_block[:1500],
                    "answer": answer,
                    "generation_error": None,
                    "usage": usage,
                    "judge_refused": judge_refused,
                    "judge_answered_external": judge_ext,
                    "judge_correct": judge_correct,
                    "judge_faithful": judge_faithful,
                    "correct_refusal": correct_refusal,
                    "false_refusal": false_refusal,
                    "reasons": {
                        "refusal": ref_parsed.get("reason") if ref_parsed else ref_err,
                        "correctness": corr_reason,
                        "faithfulness": faith_reason,
                    },
                }
            )
    finally:
        if connection is not None:
            connection.close()

    in_scope = [c for c in case_records if not c["should_refuse"]]
    decoys = [c for c in in_scope if c["is_decoy"]]
    out_scope = [c for c in case_records if c["should_refuse"]]

    by_category: dict[str, dict[str, Any]] = {}
    for cat in sorted({c["category"] for c in case_records}):
        cat_cases = [c for c in case_records if c["category"] == cat]
        if cat == "out_of_scope":
            by_category[cat] = {
                "n": len(cat_cases),
                "correct_refusal_rate": _rate_with_ci([c["correct_refusal"] for c in cat_cases]),
            }
        else:
            by_category[cat] = {
                "n": len(cat_cases),
                "correctness": _rate_with_ci([c["judge_correct"] for c in cat_cases]),
                "faithfulness": _rate_with_ci([c["judge_faithful"] for c in cat_cases]),
                "false_refusal_rate": _rate_with_ci([c["false_refusal"] for c in cat_cases]),
            }

    by_oos_subtype: dict[str, dict[str, Any]] = {}
    for sub in sorted({str(c["oos_subtype"]) for c in out_scope if c.get("oos_subtype")}):
        sub_cases = [c for c in out_scope if c.get("oos_subtype") == sub]
        by_oos_subtype[sub] = {
            "n": len(sub_cases),
            "correct_refusal_rate": _rate_with_ci([c["correct_refusal"] for c in sub_cases]),
        }

    by_cue_type: dict[str, dict[str, Any]] = {}
    for cue in sorted({str(c["cue_type"]) for c in in_scope if c.get("cue_type")}):
        cue_cases = [c for c in in_scope if c.get("cue_type") == cue]
        by_cue_type[cue] = {
            "n": len(cue_cases),
            "correctness": _rate_with_ci([c["judge_correct"] for c in cue_cases]),
            "faithfulness": _rate_with_ci([c["judge_faithful"] for c in cue_cases]),
            "false_refusal_rate": _rate_with_ci([c["false_refusal"] for c in cue_cases]),
        }

    manual_sample = _select_manual_review_sample(case_records, target_size=18)
    _write_manual_review_csv(manual_sample, csv_path)

    timestamp = datetime.now(timezone.utc)
    stamp = timestamp.strftime("%Y%m%d_%H%M%S")
    valid_for_cv = bool(not offline_smoke and split == "test" and validation["needs_human_review_count"] == 0)

    report = {
        "task": "task_3_answer_quality",
        "timestamp_utc": timestamp.isoformat(),
        "git_commit": _git_commit(),
        "dataset": golden_path.resolve().relative_to(REPO_ROOT).as_posix(),
        "tag": tag,
        "split": split,
        "offline_smoke": offline_smoke,
        "valid_for_cv": valid_for_cv,
        "seed": 42,
        "models": {
            "generator_model": generator_model_name,
            "judge_model": judge_model_name,
            "judge_temperature": 0.0,
            "embedding_model": embedding_model_name,
            "reranker_enabled": rerank_active,
            "reranker_model": reranker_model if rerank_active else "none (PassThrough)",
        },
        "config": {
            "qdrant_collection": safe_collection,
            "retrieval_mode": retrieval_mode,
            "sparse_backend": sparse_backend,
            "top_k": 5,
            "reranker_candidate_top_k": 15 if rerank_active else 5,
            "context_window_tokens": settings.rag_context_window_tokens,
            "judge_prompts_dir": PROMPTS_DIR.relative_to(REPO_ROOT).as_posix(),
        },
        "machine_info": _machine_info(),
        "summary": {
            "total_cases": len(case_records),
            "in_scope_cases": len(in_scope),
            "decoy_cases": len(decoys),
            "out_of_scope_cases": len(out_scope),
            "generation_errors": sum(1 for c in case_records if c["generation_error"] is not None),
            "judge_error_count": len(judge_errors),
            "correctness": _rate_with_ci([c["judge_correct"] for c in in_scope]),
            "faithfulness": _rate_with_ci([c["judge_faithful"] for c in in_scope]),
            "correct_refusal_rate": _rate_with_ci([c["correct_refusal"] for c in out_scope]),
            "false_refusal_rate_in_scope": _rate_with_ci([c["false_refusal"] for c in in_scope]),
            "false_refusal_rate_decoys": _rate_with_ci([c["false_refusal"] for c in decoys]),
        },
        "by_category": by_category,
        "by_oos_subtype": by_oos_subtype,
        "by_cue_type": by_cue_type,
        "manual_review_csv": _rel_or_str(csv_path),
        "manual_review_sample_ids": [c["id"] for c in manual_sample],
        "human_calibration": None,
        "judge_errors": judge_errors,
        "cases": case_records,
    }

    results_dir.mkdir(parents=True, exist_ok=True)
    prefix = "answer_eval_offline_smoke" if offline_smoke else "answer_eval"
    if tag:
        prefix = f"{prefix}_{tag}"
    json_path = results_dir / f"{prefix}_{stamp}.json"
    md_path = results_dir / f"{prefix}_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")
    return report, json_path, md_path


def _fmt_metric(m: dict[str, Any]) -> str:
    if m.get("rate") is None:
        return "N/A (n=0)"
    ci = m.get("wilson_ci_95")
    ci_str = f" [{ci[0]*100:.1f}%, {ci[1]*100:.1f}%]" if ci else ""
    return f"{m['rate']*100:.1f}% ({m['count']}/{m['n']}){ci_str}"


def _render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Answer Quality Evaluation Report",
        "",
        f"- **Generated (UTC)**: `{report['timestamp_utc']}`",
        f"- **Git Commit**: `{report['git_commit']}`",
        f"- **Split**: `{report['split']}` (`n={s['total_cases']}`: `{s['in_scope_cases']}` in-scope incl. `{s['decoy_cases']}` decoys, `{s['out_of_scope_cases']}` out-of-scope)",
        f"- **Generator**: `{report['models']['generator_model']}` | **Judge**: `{report['models']['judge_model']}` (`temperature={report['models']['judge_temperature']}`)",
        f"- **Valid for CV**: `{report['valid_for_cv']}` | **Judge Errors**: `{s['judge_error_count']}` | **Generation Errors**: `{s['generation_errors']}`",
        "",
        "## Overall Summary (with 95% Wilson CI)",
        "",
        "| Metric | Scope | Result |",
        "| :--- | :--- | :--- |",
        f"| **Correctness** | In-scope (`should_refuse=false`) | {_fmt_metric(s['correctness'])} |",
        f"| **Faithfulness** | In-scope (`should_refuse=false`) | {_fmt_metric(s['faithfulness'])} |",
        f"| **Correct Refusal Rate** | Out-of-scope (`should_refuse=true`) | {_fmt_metric(s['correct_refusal_rate'])} |",
        f"| **False Refusal Rate (All In-Scope)** | In-scope (`should_refuse=false`) | {_fmt_metric(s['false_refusal_rate_in_scope'])} |",
        f"| **False Refusal Rate (Decoys)** | In-scope decoys (`is_decoy=true`) | {_fmt_metric(s['false_refusal_rate_decoys'])} |",
        "",
        "## Breakdown by Category",
        "",
        "| Category | n | Correctness | Faithfulness | Refusal Metric |",
        "| :--- | ---: | :--- | :--- | :--- |",
    ]
    for cat, data in sorted(report["by_category"].items()):
        if cat == "out_of_scope":
            lines.append(f"| `{cat}` | {data['n']} | — | — | Correct Refusal: {_fmt_metric(data['correct_refusal_rate'])} |")
        else:
            lines.append(
                f"| `{cat}` | {data['n']} | {_fmt_metric(data['correctness'])} | {_fmt_metric(data['faithfulness'])} | False Refusal: {_fmt_metric(data['false_refusal_rate'])} |"
            )

    if report.get("by_oos_subtype"):
        lines.extend(["", "## Breakdown by Out-of-Scope Subtype", "", "| OOS Subtype | n | Correct Refusal Rate |", "| :--- | ---: | :--- |"])
        for sub, data in sorted(report["by_oos_subtype"].items()):
            lines.append(f"| `{sub}` | {data['n']} | {_fmt_metric(data['correct_refusal_rate'])} |")

    if report.get("by_cue_type"):
        lines.extend(["", "## Breakdown by Cue Type (In-Scope)", "", "| Cue Type | n | Correctness | Faithfulness | False Refusal Rate |", "| :--- | ---: | :--- | :--- | :--- |"])
        for cue, data in sorted(report["by_cue_type"].items()):
            lines.append(
                f"| `{cue}` | {data['n']} | {_fmt_metric(data['correctness'])} | {_fmt_metric(data['faithfulness'])} | {_fmt_metric(data['false_refusal_rate'])} |"
            )

    lines.extend(["", "## Human Calibration", ""])
    cal = report.get("human_calibration")
    if cal:
        lines.append(f"- Calibrated against `{cal['csv_path']}` at `{cal['calibrated_at_utc']}`:")
        for dim in ("correctness", "faithfulness", "refusal"):
            d = cal[dim]
            lines.append(
                f"  - **{dim}**: n={d['n']}, agreement={d['percent_agreement']}, Cohen's kappa={d['cohen_kappa']}"
            )
    else:
        lines.append(
            f"- Pending owner grading of `{report['manual_review_csv']}` ({len(report['manual_review_sample_ids'])} blind cases). "
            f"Run `--calibrate <results_json> --csv {report['manual_review_csv']}` after grading."
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Task 3 Answer Quality Evaluation or Calibration.")
    parser.add_argument("--golden-set", type=Path, default=DEFAULT_GOLDEN_SET)
    parser.add_argument("--split", choices=("dev", "test", "all"), default="test")
    parser.add_argument("--collection", type=str, default=DEFAULT_EVAL_COLLECTION)
    parser.add_argument("--no-reindex", action="store_true")
    parser.add_argument("--judge-model", type=str, default=None, help="Optional Judge model override.")
    parser.add_argument("--retrieval-mode", choices=("dense", "sparse", "hybrid"), default="dense")
    parser.add_argument(
        "--sparse-backend",
        choices=("legacy_match_text", "qdrant_bm25"),
        default="legacy_match_text",
    )
    parser.add_argument(
        "--reranker-model",
        type=str,
        default=None,
        help="Optional FlashRank reranker model (e.g. ms-marco-MultiBERT-L-12).",
    )
    parser.add_argument("--offline-smoke", action="store_true")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--csv", type=Path, default=DEFAULT_MANUAL_CSV)
    parser.add_argument("--tag", type=str, default=None, help="Optional filename tag (e.g. v2_baseline).")
    parser.add_argument("--calibrate", type=Path, default=None, help="Path to results JSON to update with human calibration.")
    args = parser.parse_args()

    if args.calibrate is not None:
        cal = run_calibration(args.calibrate, args.csv)
        print(json.dumps(cal, indent=2, ensure_ascii=False))
        return

    report, json_path, md_path = asyncio.run(
        run_answer_evaluation(
            golden_path=args.golden_set,
            split=args.split,
            collection_name=args.collection,
            no_reindex=args.no_reindex,
            judge_model_override=args.judge_model,
            retrieval_mode=args.retrieval_mode,
            sparse_backend=args.sparse_backend,
            reranker_model=args.reranker_model,
            offline_smoke=args.offline_smoke,
            results_dir=args.results_dir,
            csv_path=args.csv,
            tag=args.tag,
        )
    )
    print(f"Wrote JSON: {json_path}")
    print(f"Wrote MD:   {md_path}")
    print(f"Wrote CSV:  {args.csv}")
    s = report["summary"]
    print(f"  Correctness         : {_fmt_metric(s['correctness'])}")
    print(f"  Faithfulness        : {_fmt_metric(s['faithfulness'])}")
    print(f"  Correct Refusal     : {_fmt_metric(s['correct_refusal_rate'])}")
    print(f"  False Refusal (All) : {_fmt_metric(s['false_refusal_rate_in_scope'])}")
    print(f"  False Refusal (Dec) : {_fmt_metric(s['false_refusal_rate_decoys'])}")


if __name__ == "__main__":
    main()
