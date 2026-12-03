"""LangChain retriever backed by Qdrant and MongoDB active-version scope."""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever
from pydantic import ConfigDict, field_validator

from app.shared.config import settings
from app.rag.embeddings import get_embeddings
from app.rag.vector_index import VectorFilter, VectorIndex

RetrievalMode = Literal["auto", "dense", "sparse", "hybrid"]
_VALID_RETRIEVAL_MODES: frozenset[str] = frozenset({"auto", "dense", "sparse", "hybrid"})


class QdrantActiveVersionRetriever(BaseRetriever):
    """Retrieve only points whose version is currently active in MongoDB."""

    vector_index: Any
    embeddings: Any | None = None
    repository: Any | None = None
    active_version_ids: tuple[str, ...] | None = None
    top_k: int = 5
    retrieval_mode: RetrievalMode = "auto"

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @field_validator("retrieval_mode")
    @classmethod
    def _validate_retrieval_mode(cls, value: str) -> str:
        mode = value.strip().lower()
        if mode not in _VALID_RETRIEVAL_MODES:
            raise ValueError(
                f"retrieval_mode phải là một trong {sorted(_VALID_RETRIEVAL_MODES)}"
            )
        return mode

    def _effective_retrieval_mode(self) -> str:
        if self.retrieval_mode != "auto":
            return self.retrieval_mode
        return "hybrid" if getattr(settings, "hybrid_search_enabled", False) else "dense"

    def _allowed_versions(self) -> tuple[str, ...]:
        if self.active_version_ids is not None:
            return self.active_version_ids
        if self.repository is None:
            raise ValueError("Retriever thiếu active-version source")
        return tuple(self.repository.list_active_version_ids())

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun,
    ) -> list[Document]:
        version_ids = self._allowed_versions()
        if not version_ids:
            return []
        filters = VectorFilter(version_ids=version_ids)
        mode = self._effective_retrieval_mode()
        if mode == "sparse":
            results = self.vector_index.query_hybrid(
                query_text=query,
                query_vector=None,
                limit=self.top_k,
                filters=filters,
                rrf_k=getattr(settings, "hybrid_rrf_k", 60),
            )
        else:
            if self.embeddings is None:
                raise ValueError("Embeddings client chưa sẵn sàng cho dense/hybrid retrieval")
            query_vector = self.embeddings.embed_query(query)
            if mode == "hybrid":
                results = self.vector_index.query_hybrid(
                    query_text=query,
                    query_vector=query_vector,
                    limit=self.top_k,
                    filters=filters,
                    rrf_k=getattr(settings, "hybrid_rrf_k", 60),
                )
            else:
                results = self.vector_index.query(
                    query_vector,
                    limit=self.top_k,
                    filters=filters,
                )
        documents: list[Document] = []
        seen_parents: set[str] = set()
        parent_child_active = getattr(settings, "parent_child_enabled", False)

        for result in results:
            if parent_child_active and result.parent_id and result.parent_text:
                if result.parent_id in seen_parents:
                    continue
                seen_parents.add(result.parent_id)
                content = result.parent_text
            else:
                content = result.chunk_text

            documents.append(
                Document(
                    page_content=content,
                    metadata={
                        "source": result.file_name,
                        "file_name": result.file_name,
                        "document_id": result.document_id,
                        "version_id": result.version_id,
                        "chunk_id": result.point_id,
                        "chunk_index": result.chunk_index,
                        "page": result.page,
                        "score": result.score,
                        **({"sheet_name": result.sheet_name, "row_index": result.row_index} if result.sheet_name is not None else {}),
                        **({"parent_id": result.parent_id} if result.parent_id is not None else {}),
                    },
                )
            )
        return documents


def get_retriever(
    *,
    database: Any | None = None,
    qdrant_client: Any | None = None,
    embeddings: Embeddings | None = None,
    vector_index: VectorIndex | None = None,
    repository: Any | None = None,
    active_version_ids: tuple[str, ...] | None = None,
    collection_name: str | None = None,
    top_k: int | None = None,
    retrieval_mode: RetrievalMode = "auto",
) -> BaseRetriever:
    """Compose the production or isolated-evaluation Qdrant retriever."""
    resolved_index = vector_index
    if resolved_index is None:
        if qdrant_client is None:
            raise ValueError("Qdrant client chưa sẵn sàng")
        from app.infrastructure.qdrant_vector_index import QdrantVectorIndex
        resolved_index = QdrantVectorIndex(
            qdrant_client,
            collection_name or settings.qdrant_collection,
        )
    resolved_repository = repository
    if resolved_repository is None and active_version_ids is None:
        if database is None:
            raise ValueError("MongoDB database chưa sẵn sàng")
        from app.documents.repository import MongoDocumentRepository
        resolved_repository = MongoDocumentRepository(database)
    resolved_embeddings = (
        embeddings
        if embeddings is not None
        else (None if retrieval_mode == "sparse" else get_embeddings())
    )
    return QdrantActiveVersionRetriever(
        vector_index=resolved_index,
        embeddings=resolved_embeddings,
        repository=resolved_repository,
        active_version_ids=active_version_ids,
        top_k=top_k if top_k is not None else (
            settings.reranker_candidate_top_k if getattr(settings, "reranker_enabled", False) else settings.top_k
        ),
        retrieval_mode=retrieval_mode,
    )
