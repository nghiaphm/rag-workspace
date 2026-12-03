"""Shared history-aware RAG preparation for JSON and SSE transports."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import nullcontext
from dataclasses import dataclass, replace
import time
from typing import Any

from langchain_core.documents import Document
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.prompt_values import PromptValue

from app.shared.config import settings
from app.shared.observability import (
    NoOpTracer,
    TraceContext,
    Tracer,
    get_metrics_recorder,
)
from app.chat.context_budget import (
    BudgetedContext,
    ContextBudgetBuilder,
    ContextBudgetConfig,
)
from app.conversations.models import SessionScope, SessionScopeMode
from app.conversations.repository import MongoConversationRepository
from app.documents.models import DocumentStatus
from app.documents.repository import (
    MongoDocumentRepository,
    RepositoryNotFoundError,
)
from app.conversations.history import ConversationHistoryLoader, HistoryTurn
from app.chat.events import ProviderStreamChunk
from app.chat.query_rewriting import (
    QueryRewriteResult,
    RewriteMetrics,
    RewriteStatus,
    create_query_rewriter,
)
from app.rag.llm import get_grader_llm, get_llm
from app.rag.prompt import (
    SYSTEM_INSTRUCTION,
    format_context_blocks,
    format_history,
    get_history_aware_rag_prompt,
)
from app.rag.retriever import get_retriever
from app.rag.reranker import get_reranker
from app.chat.multi_query import create_multi_query_expander
from app.chat.corrective import (
    CorrectiveOutcome,
    CorrectiveRagRunner,
    create_corrective_runner,
)
from app.chat.ui_context import (
    UiPageContext,
    fit_ui_system_instruction,
    format_dashboard_snapshot_context,
)


@dataclass(frozen=True)
class PreparedRagStream:
    """One immutable RAG request shared by non-stream and stream generation."""

    prompt_value: PromptValue
    sources: list[dict]
    original_query: str = ""
    retrieval_query: str = ""
    history_turns: tuple[HistoryTurn, ...] = ()
    active_version_ids: tuple[str, ...] = ()
    budget: BudgetedContext | None = None
    rewrite: QueryRewriteResult | None = None
    corrective_outcome: CorrectiveOutcome | None = None


async def _retrieve_for_queries(retriever: Any, queries: list[str]) -> list[Document]:
    """Retrieve candidate documents across one or more expanded queries with deduplication."""
    if not queries:
        return []
    if len(queries) == 1:
        return await asyncio.to_thread(retriever.invoke, queries[0])

    combined_docs: list[Document] = []
    seen: set[Any] = set()
    for q in queries:
        docs = await asyncio.to_thread(retriever.invoke, q)
        for doc in docs:
            cid = doc.metadata.get("chunk_id")
            pid = doc.metadata.get("parent_id")
            key = cid or pid or (doc.metadata.get("version_id"), doc.metadata.get("chunk_index")) or doc.page_content
            if key not in seen:
                seen.add(key)
                combined_docs.append(doc)
    return combined_docs


async def prepare_rag_request(
    question: str,
    *,
    database: Any,
    qdrant_client: Any,
    session_id: str | None = None,
    reranker: Any | None = None,
    multi_query_expander: Any | None = None,
    tracer: Tracer | None = None,
    trace: TraceContext | None = None,
    corrective_runner: CorrectiveRagRunner | None = None,
    ui_context: UiPageContext | None = None,
) -> PreparedRagStream:
    """Load history/scope, rewrite retrieval query, retrieve and budget one prompt."""
    document_repository = MongoDocumentRepository(database)
    history_turns: tuple[HistoryTurn, ...] = ()
    scope = SessionScope()
    if session_id is not None:
        conversation_repository = MongoConversationRepository(database)
        loaded = await asyncio.to_thread(
            ConversationHistoryLoader(conversation_repository).load,
            session_id,
        )
        history_turns = loaded.turns
        scope = loaded.scope

    active_version_ids = await asyncio.to_thread(
        _resolve_active_version_ids,
        document_repository,
        scope,
    )
    retriever = get_retriever(
        qdrant_client=qdrant_client,
        active_version_ids=active_version_ids,
    )
    return await prepare_rag_request_from_components(
        question,
        history_turns=history_turns,
        active_version_ids=active_version_ids,
        retriever=retriever,
        reranker=reranker,
        multi_query_expander=multi_query_expander,
        tracer=tracer,
        trace=trace,
        corrective_runner=corrective_runner,
        **({"ui_context": ui_context} if ui_context is not None else {}),
    )


async def prepare_rag_request_from_components(
    question: str,
    *,
    history_turns: tuple[HistoryTurn, ...],
    active_version_ids: tuple[str, ...],
    retriever: Any,
    query_rewriter: Any | None = None,
    budget_builder: ContextBudgetBuilder | None = None,
    reranker: Any | None = None,
    multi_query_expander: Any | None = None,
    tracer: Tracer | None = None,
    trace: TraceContext | None = None,
    corrective_runner: CorrectiveRagRunner | None = None,
    ui_context: UiPageContext | None = None,
) -> PreparedRagStream:
    """Pure integration seam shared by production and isolated evaluation."""
    owns_trace = trace is None
    active_trace = trace or (tracer or NoOpTracer()).trace(
        "rag_prepare",
        input={"question": question, "active_version_count": len(active_version_ids)},
    )
    metrics = get_metrics_recorder()
    with active_trace if owns_trace else nullcontext():
        resolved_budget_builder = budget_builder or ContextBudgetBuilder(
            ContextBudgetConfig.from_settings(settings)
        )
        effective_system_instruction = fit_ui_system_instruction(
            SYSTEM_INSTRUCTION,
            ui_context,
            resolved_budget_builder.counter.system,
            resolved_budget_builder.config.system_max_tokens,
        )
        history_budget = resolved_budget_builder.build(
            system=effective_system_instruction,
            history_turns=history_turns,
            chunks=(),
            query=question,
        )
        t0 = time.perf_counter()
        with active_trace.span("query_rewrite", input={"question": question}) as span:
            if query_rewriter is None and not getattr(settings, "query_rewrite_enabled", True):
                rewrite = QueryRewriteResult(
                    original_query=question,
                    retrieval_query=question,
                    rewritten=False,
                    status=RewriteStatus.SKIPPED_INDEPENDENT,
                    dependency_reason="disabled_by_config",
                    metrics=RewriteMetrics(0, 0.0, 0, 0, 0, "none"),
                )
            else:
                rewriter = query_rewriter or create_query_rewriter(settings)
                rewrite = await rewriter.rewrite(
                    question, history_budget.history_turns
                )
            span.set_output({"retrieval_query": rewrite.retrieval_query})
            span.set_attribute("mode", getattr(rewrite.metrics, "mode", "unknown"))
        metrics.record_stage_duration(stage="rewrite", duration_seconds=time.perf_counter() - t0)

        t0 = time.perf_counter()
        with active_trace.span("multi_query", input={"query": rewrite.retrieval_query}) as span:
            expander = multi_query_expander or create_multi_query_expander(settings)
            queries = await expander.expand(rewrite.retrieval_query)
            span.set_output({"query_count": len(queries)})
        metrics.record_stage_duration(stage="multi_query", duration_seconds=time.perf_counter() - t0)

        t0 = time.perf_counter()
        with active_trace.span("retrieval", input={"queries": list(queries)}) as span:
            raw_documents = await _retrieve_for_queries(retriever, queries)
            span.set_output({"raw_count": len(raw_documents)})
        metrics.record_stage_duration(stage="retrieval", duration_seconds=time.perf_counter() - t0)

        t0 = time.perf_counter()
        with active_trace.span("rerank", input={"raw_count": len(raw_documents)}) as span:
            resolved_reranker = reranker if reranker is not None else get_reranker()
            documents = await asyncio.to_thread(
                resolved_reranker.rerank,
                rewrite.retrieval_query,
                raw_documents,
                top_k=settings.top_k,
                relevance_threshold=settings.reranker_relevance_threshold,
            )
            span.set_output({"selected_count": len(documents)})
        metrics.record_stage_duration(stage="rerank", duration_seconds=time.perf_counter() - t0)

        final_retrieval_query = rewrite.retrieval_query
        corrective_outcome: CorrectiveOutcome | None = None
        if corrective_runner is not None or settings.corrective_rag_enabled:
            t0 = time.perf_counter()
            runner = corrective_runner or create_corrective_runner(
                llm=get_grader_llm(),
                max_retries=settings.corrective_max_retries,
            )

            async def _retrieve_and_rerank(retry_query: str) -> list[Document]:
                retry_queries = await expander.expand(retry_query)
                retry_raw = await _retrieve_for_queries(retriever, retry_queries)
                return await asyncio.to_thread(
                    resolved_reranker.rerank,
                    retry_query,
                    retry_raw,
                    top_k=settings.top_k,
                    relevance_threshold=settings.reranker_relevance_threshold,
                )

            corrective_outcome = await runner.run(
                question=question,
                initial_query=rewrite.retrieval_query,
                initial_documents=documents,
                retrieve_and_rerank=_retrieve_and_rerank,
                trace=active_trace,
            )
            documents = corrective_outcome.documents
            final_retrieval_query = corrective_outcome.final_query
            metrics.record_stage_duration(stage="corrective", duration_seconds=time.perf_counter() - t0)

        dashboard_block = format_dashboard_snapshot_context(ui_context)
        effective_dashboard_block = ""
        chunk_budget_builder = resolved_budget_builder
        if dashboard_block:
            dashboard_tokens = resolved_budget_builder.counter.human(dashboard_block)
            if dashboard_tokens < resolved_budget_builder.config.chunks_max_tokens:
                effective_dashboard_block = dashboard_block
                chunk_budget_builder = ContextBudgetBuilder(
                    replace(
                        resolved_budget_builder.config,
                        chunks_max_tokens=max(
                            1,
                            resolved_budget_builder.config.chunks_max_tokens - dashboard_tokens,
                        ),
                    )
                )

        with active_trace.span("context_budget", input={"candidate_count": len(documents)}) as span:
            budget = chunk_budget_builder.build(
                system=effective_system_instruction,
                history_turns=history_turns,
                chunks=format_context_blocks(documents),
                query=question,
            )
            span.set_output({"budgeted_chunks": len(budget.chunks)})
        selected_documents = documents[: len(budget.chunks)]
        active_trace.set_output(
            {
                "source_count": len(selected_documents),
                "budgeted_chunks": len(budget.chunks),
            }
        )
        if effective_dashboard_block and budget.chunks:
            context = effective_dashboard_block + "\n\n" + "\n\n".join(budget.chunks)
        elif effective_dashboard_block:
            context = effective_dashboard_block
        elif budget.chunks:
            context = "\n\n".join(budget.chunks)
        else:
            context = "(không có tài liệu liên quan)"
        prompt_value = get_history_aware_rag_prompt(
            system_instruction=effective_system_instruction,
        ).invoke(
            {
                "history": format_history(budget.history_turns),
                "context": context,
                # Generation always receives the original (possibly budget-truncated)
                # query, never the rewritten retrieval query.
                "question": budget.query,
            }
        )
        return PreparedRagStream(
            prompt_value=prompt_value,
            sources=[_to_source(document) for document in selected_documents],
            original_query=question,
            retrieval_query=final_retrieval_query,
            history_turns=budget.history_turns,
            active_version_ids=active_version_ids,
            budget=budget,
            rewrite=rewrite,
            corrective_outcome=corrective_outcome,
        )


async def answer_question_async(
    question: str,
    *,
    database: Any,
    qdrant_client: Any,
    session_id: str | None = None,
    ui_context: UiPageContext | None = None,
    tracer: Tracer | None = None,
) -> dict:
    """Prepare through the shared builder and generate one non-stream response."""
    if tracer is not None:
        with tracer.trace("rag_turn", session_id=session_id, input={"question": question}) as turn_trace:
            prepared = await prepare_rag_request(
                question,
                database=database,
                qdrant_client=qdrant_client,
                session_id=session_id,
                trace=turn_trace,
                **({"ui_context": ui_context} if ui_context is not None else {}),
            )
            with turn_trace.span("generation", input={"source_count": len(prepared.sources)}) as gen_span:
                result = await generate_prepared_answer(prepared)
                usage = result.get("usage")
                if isinstance(usage, dict):
                    gen_span.record_usage(
                        prompt_tokens=int(usage.get("input_tokens", 0)),
                        completion_tokens=int(usage.get("output_tokens", 0)),
                        total_tokens=int(usage.get("total_tokens", 0)),
                    )
                gen_span.set_output({"answer_chars": len(result.get("answer") or "")})
            turn_trace.set_output(
                {
                    "answer_chars": len(result.get("answer") or ""),
                    "source_count": len(result.get("sources") or ()),
                }
            )
            return result

    prepared = await prepare_rag_request(
        question,
        database=database,
        qdrant_client=qdrant_client,
        session_id=session_id,
        **({"ui_context": ui_context} if ui_context is not None else {}),
    )
    return await generate_prepared_answer(prepared)


async def generate_prepared_answer(
    prepared: PreparedRagStream,
    *,
    llm: BaseChatModel | None = None,
) -> dict:
    """Generate a non-stream result from the exact prompt shared with SSE."""
    metrics = get_metrics_recorder()
    t0 = time.perf_counter()
    response = await (llm or get_llm()).ainvoke(prepared.prompt_value)
    metrics.record_stage_duration(stage="generation", duration_seconds=time.perf_counter() - t0)
    answer = _text_delta(response)
    if answer is None or not answer.strip():
        raise ValueError("LLM không trả nội dung")
    usage = _usage_from_chunk(response)
    if usage:
        metrics.record_llm_tokens(direction="input", count=usage["input_tokens"])
        metrics.record_llm_tokens(direction="output", count=usage["output_tokens"])
    return {
        "answer": answer,
        "sources": prepared.sources,
        "usage": usage,
    }


def answer_question(
    question: str,
    *,
    database: Any,
    qdrant_client: Any,
    session_id: str | None = None,
    ui_context: UiPageContext | None = None,
    tracer: Tracer | None = None,
) -> dict:
    """Compatibility wrapper for scripts that still execute the stateless path sync."""
    return asyncio.run(
        answer_question_async(
            question,
            database=database,
            qdrant_client=qdrant_client,
            session_id=session_id,
            **({"ui_context": ui_context} if ui_context is not None else {}),
            **({"tracer": tracer} if tracer is not None else {}),
        )
    )


def prepare_rag_stream(
    question: str,
    *,
    database: Any,
    qdrant_client: Any,
    session_id: str | None = None,
    ui_context: UiPageContext | None = None,
    tracer: Tracer | None = None,
) -> PreparedRagStream:
    """Compatibility wrapper for non-async callers and older smoke tests."""
    return asyncio.run(
        prepare_rag_request(
            question,
            database=database,
            qdrant_client=qdrant_client,
            session_id=session_id,
            **({"ui_context": ui_context} if ui_context is not None else {}),
            **({"tracer": tracer} if tracer is not None else {}),
        )
    )


async def astream_rag_answer(
    prepared: PreparedRagStream,
    *,
    llm: BaseChatModel | None = None,
) -> AsyncIterator[ProviderStreamChunk]:
    """Consume Groq/OpenAI-compatible async chunks and normalize text plus usage."""
    metrics = get_metrics_recorder()
    t0 = time.perf_counter()
    last_usage: dict[str, int] | None = None
    resolved_llm = llm if llm is not None else get_llm()
    try:
        async for chunk in resolved_llm.astream(prepared.prompt_value):
            usage = _usage_from_chunk(chunk)
            if usage is not None:
                last_usage = usage
            yield ProviderStreamChunk(
                content=_text_delta(chunk),
                usage=usage,
            )
    finally:
        metrics.record_stage_duration(stage="generation", duration_seconds=time.perf_counter() - t0)
        if last_usage:
            metrics.record_llm_tokens(direction="input", count=last_usage["input_tokens"])
            metrics.record_llm_tokens(direction="output", count=last_usage["output_tokens"])


def _resolve_active_version_ids(
    repository: MongoDocumentRepository,
    scope: SessionScope,
) -> tuple[str, ...]:
    """Resolve a server-owned session scope to active versions only."""
    if scope.mode is SessionScopeMode.ALL_ACTIVE:
        return tuple(repository.list_active_version_ids())

    version_ids: list[str] = []
    for document_id in scope.document_ids:
        try:
            document = repository.get_document(document_id)
        except RepositoryNotFoundError:
            continue
        if (
            document.status is DocumentStatus.INDEXED
            and document.active_version_id is not None
            and document.deleted_at is None
        ):
            version_ids.append(document.active_version_id)
    return tuple(version_ids)


def _text_delta(chunk: Any) -> str | None:
    """Keep only textual provider content; ignore tool/control/empty chunks."""
    content = getattr(chunk, "content", chunk)
    if isinstance(content, str):
        return content or None
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    text = "".join(parts)
    return text or None


def _usage_from_chunk(chunk: Any) -> dict[str, int] | None:
    """Normalize LangChain/OpenAI-compatible usage without trusting unknown shapes."""
    candidates = [getattr(chunk, "usage_metadata", None), getattr(chunk, "usage", None)]
    response_metadata = getattr(chunk, "response_metadata", None)
    if isinstance(response_metadata, dict):
        candidates.extend(
            [response_metadata.get("usage"), response_metadata.get("usage_metadata")]
        )
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        input_tokens = raw.get("input_tokens", raw.get("prompt_tokens"))
        output_tokens = raw.get("output_tokens", raw.get("completion_tokens"))
        total_tokens = raw.get("total_tokens")
        if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
            continue
        if input_tokens < 0 or output_tokens < 0:
            continue
        if not isinstance(total_tokens, int):
            total_tokens = input_tokens + output_tokens
        if total_tokens < input_tokens + output_tokens:
            continue
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
        }
    return None


def _to_source(document: Document) -> dict:
    metadata = document.metadata
    return {
        "file_name": metadata.get("file_name"),
        "source": metadata.get("source"),
        "document_id": metadata.get("document_id"),
        "version_id": metadata.get("version_id"),
        "chunk_id": metadata.get("chunk_id"),
        "chunk_index": metadata.get("chunk_index"),
        "page": metadata.get("page"),
        **({"sheet_name": metadata["sheet_name"], "row_index": metadata.get("row_index")} if metadata.get("sheet_name") is not None else {}),
    }
