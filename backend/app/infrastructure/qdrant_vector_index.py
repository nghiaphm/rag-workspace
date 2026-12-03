"""Qdrant Cloud adapter cho backend-neutral :mod:`app.rag.vector_index` contract."""

from __future__ import annotations

import math
from typing import Any, Sequence

from qdrant_client.http.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchText,
    MatchValue,
    Modifier,
    PayloadSchemaType,
    PointStruct,
    SparseVector,
    SparseVectorParams,
    VectorParams,
)

from app.rag.sparse import text_to_sparse_vector
from app.rag.vector_index import (
    VectorCollectionMismatchError,
    VectorConflictError,
    VectorFilter,
    VectorIndex,
    VectorIndexError,
    VectorRecord,
    VectorSearchResult,
)
from app.shared.config import settings

BM25_SPARSE_VECTOR_NAME = "bm25"


class QdrantVectorIndex(VectorIndex):
    def __init__(
        self,
        client: Any,
        collection_name: str,
        *,
        sparse_backend: str | None = None,
    ):
        if client is None:
            raise VectorIndexError("Qdrant chưa kết nối")
        self._client = client
        self._collection_name = collection_name
        resolved_backend = (
            sparse_backend
            if sparse_backend is not None
            else getattr(settings, "hybrid_sparse_backend", "legacy_match_text")
        )
        self._sparse_backend = str(resolved_backend or "legacy_match_text").strip().lower()

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @staticmethod
    def _to_qdrant_filter(filters: VectorFilter | None) -> Filter | None:
        if filters is None or filters.is_empty:
            return None
        values = (
            ("document_id", filters.document_id),
            ("version_id", filters.version_id),
            ("file_name", filters.file_name),
        )
        must = [
            FieldCondition(key=key, match=MatchValue(value=value))
            for key, value in values
            if value is not None
        ]
        if filters.version_ids is not None:
            must.append(
                FieldCondition(
                    key="version_id",
                    match=MatchAny(any=list(filters.version_ids)),
                )
            )
        access_should: list[FieldCondition] = []
        if filters.owner_id is not None:
            access_should.append(
                FieldCondition(key="owner_id", match=MatchValue(value=filters.owner_id))
            )
        if filters.allowed_roles is not None:
            access_should.append(
                FieldCondition(
                    key="allowed_roles",
                    match=MatchAny(any=list(filters.allowed_roles)),
                )
            )
        if access_should:
            must.append(Filter(should=access_should))
        return Filter(must=must)

    @staticmethod
    def _validate_records(records: Sequence[VectorRecord]) -> int:
        if not records:
            raise VectorIndexError("Danh sách vector records không được rỗng")
        vector_size = len(records[0].vector)
        if vector_size <= 0 or any(len(record.vector) != vector_size for record in records):
            raise VectorIndexError("Embedding vectors không cùng dimension")
        point_ids = [record.point_id for record in records]
        if len(set(point_ids)) != len(point_ids):
            raise VectorConflictError("Point ID bị trùng trong request")
        return vector_size

    def _points(self, records: Sequence[VectorRecord]) -> list[PointStruct]:
        points: list[PointStruct] = []
        use_bm25 = self._sparse_backend == "qdrant_bm25"
        for record in records:
            if use_bm25:
                indices, values = text_to_sparse_vector(record.chunk_text)
                vec_payload: Any = {
                    "": list(record.vector),
                    BM25_SPARSE_VECTOR_NAME: SparseVector(indices=indices, values=values),
                }
            else:
                vec_payload = list(record.vector)
            points.append(
                PointStruct(
                    id=record.point_id,
                    vector=vec_payload,
                    payload=record.payload(),
                )
            )
        return points

    def ensure_collection(self, vector_size: int) -> None:
        if vector_size <= 0:
            raise VectorIndexError("Embedding dimension không hợp lệ")
        try:
            if not self._client.collection_exists(self.collection_name):
                try:
                    create_kwargs: dict[str, Any] = {
                        "collection_name": self.collection_name,
                        "vectors_config": VectorParams(size=vector_size, distance=Distance.COSINE),
                    }
                    if self._sparse_backend == "qdrant_bm25":
                        create_kwargs["sparse_vectors_config"] = {
                            BM25_SPARSE_VECTOR_NAME: SparseVectorParams(modifier=Modifier.IDF)
                        }
                    self._client.create_collection(**create_kwargs)
                except Exception:
                    if not self._client.collection_exists(self.collection_name):
                        raise

            info = self._client.get_collection(self.collection_name)
            vectors = info.config.params.vectors
            if not isinstance(vectors, VectorParams):
                raise VectorCollectionMismatchError("Collection không dùng unnamed dense vector")
            if vectors.size != vector_size or vectors.distance != Distance.COSINE:
                raise VectorCollectionMismatchError(
                    "Collection không khớp embedding dimension hoặc cosine distance"
                )
            for field_name in ("document_id", "version_id", "file_name"):
                if field_name not in info.payload_schema:
                    self._client.create_payload_index(
                        collection_name=self.collection_name,
                        field_name=field_name,
                        field_schema=PayloadSchemaType.KEYWORD,
                        wait=True,
                    )
            if "chunk_text" not in info.payload_schema:
                try:
                    from qdrant_client.http.models import TextIndexParams, TokenizerType
                    self._client.create_payload_index(
                        collection_name=self.collection_name,
                        field_name="chunk_text",
                        field_schema=TextIndexParams(
                            type="text",
                            tokenizer=TokenizerType.WORD,
                            lowercase=True,
                        ),
                        wait=True,
                    )
                except Exception:
                    pass
        except VectorIndexError:
            raise
        except Exception as exc:
            raise VectorIndexError("Không thể khởi tạo hoặc xác minh Qdrant collection") from exc

    def add(self, records: list[VectorRecord]) -> None:
        vector_size = self._validate_records(records)
        self.ensure_collection(vector_size)
        try:
            existing = self._client.retrieve(
                collection_name=self.collection_name,
                ids=[record.point_id for record in records],
                with_payload=False,
                with_vectors=False,
            )
            if existing:
                raise VectorConflictError("Một hoặc nhiều point ID đã tồn tại")
            self._client.upsert(
                collection_name=self.collection_name,
                points=self._points(records),
                wait=True,
            )
        except VectorIndexError:
            raise
        except Exception as exc:
            raise VectorIndexError("Không thể add vectors vào Qdrant") from exc

    def upsert(self, records: list[VectorRecord]) -> None:
        vector_size = self._validate_records(records)
        self.ensure_collection(vector_size)
        try:
            self._client.upsert(
                collection_name=self.collection_name,
                points=self._points(records),
                wait=True,
            )
        except Exception as exc:
            raise VectorIndexError("Không thể upsert vectors vào Qdrant") from exc

    def query(
        self,
        query_vector: list[float] | tuple[float, ...],
        *,
        limit: int,
        filters: VectorFilter | None = None,
    ) -> list[VectorSearchResult]:
        vector = [float(value) for value in query_vector]
        if not vector or any(not math.isfinite(value) for value in vector):
            raise ValueError("query_vector phải có giá trị hữu hạn và không rỗng")
        if limit <= 0:
            raise ValueError("limit phải lớn hơn 0")
        try:
            if not self._client.collection_exists(self.collection_name):
                return []
            response = self._client.query_points(
                collection_name=self.collection_name,
                query=vector,
                query_filter=self._to_qdrant_filter(filters),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
            results: list[VectorSearchResult] = []
            for point in response.points:
                payload = point.payload or {}
                try:
                    results.append(
                        VectorSearchResult(
                            point_id=str(point.id),
                            document_id=str(payload["document_id"]),
                            version_id=str(payload["version_id"]),
                            chunk_index=int(payload["chunk_index"]),
                            file_name=str(payload["file_name"]),
                            chunk_text=str(payload["chunk_text"]),
                            page=None if payload.get("page") is None else int(payload["page"]),
                            score=float(point.score),
                            sheet_name=payload.get("sheet_name"),
                            row_index=payload.get("row_index"),
                            parent_id=payload.get("parent_id"),
                            parent_text=payload.get("parent_text"),
                        )
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    raise VectorIndexError("Qdrant point thiếu payload bắt buộc") from exc
            return results
        except VectorIndexError:
            raise
        except Exception as exc:
            raise VectorIndexError("Không thể query vectors từ Qdrant") from exc

    def query_hybrid(
        self,
        query_text: str,
        query_vector: list[float] | tuple[float, ...] | None = None,
        *,
        limit: int,
        filters: VectorFilter | None = None,
        rrf_k: int = 60,
    ) -> list[VectorSearchResult]:
        if limit <= 0:
            raise ValueError("limit phải lớn hơn 0")
        try:
            if not self._client.collection_exists(self.collection_name):
                return []
        except Exception as exc:
            raise VectorIndexError("Không thể kiểm tra tồn tại collection trong Qdrant") from exc

        # 1. Dense vector search
        dense_results: list[VectorSearchResult] = []
        if query_vector is not None:
            dense_results = self.query(query_vector, limit=limit, filters=filters)

        # 2. Sparse / Keyword search
        keyword_results: list[VectorSearchResult] = []
        clean_text = query_text.strip()
        if clean_text and self._sparse_backend == "qdrant_bm25":
            indices, values = text_to_sparse_vector(clean_text, is_query=True)
            if indices:
                try:
                    sparse_response = self._client.query_points(
                        collection_name=self.collection_name,
                        query=SparseVector(indices=indices, values=values),
                        using=BM25_SPARSE_VECTOR_NAME,
                        query_filter=self._to_qdrant_filter(filters),
                        limit=limit,
                        with_payload=True,
                        with_vectors=False,
                    )
                    for point in sparse_response.points:
                        payload = point.payload or {}
                        try:
                            keyword_results.append(
                                VectorSearchResult(
                                    point_id=str(point.id),
                                    document_id=str(payload["document_id"]),
                                    version_id=str(payload["version_id"]),
                                    chunk_index=int(payload["chunk_index"]),
                                    file_name=str(payload["file_name"]),
                                    chunk_text=str(payload["chunk_text"]),
                                    page=None if payload.get("page") is None else int(payload["page"]),
                                    score=float(point.score),
                                    sheet_name=payload.get("sheet_name"),
                                    row_index=payload.get("row_index"),
                                    parent_id=payload.get("parent_id"),
                                    parent_text=payload.get("parent_text"),
                                )
                            )
                        except (KeyError, TypeError, ValueError):
                            continue
                except Exception:
                    keyword_results = []
        elif clean_text:
            try:
                base_filter = self._to_qdrant_filter(filters)
                text_condition = FieldCondition(key="chunk_text", match=MatchText(text=clean_text))
                if base_filter is None:
                    keyword_filter = Filter(must=[text_condition])
                else:
                    must_list = list(base_filter.must or [])
                    must_list.append(text_condition)
                    keyword_filter = Filter(must=must_list)

                records, _ = self._client.scroll(
                    collection_name=self.collection_name,
                    scroll_filter=keyword_filter,
                    limit=limit,
                    with_payload=True,
                    with_vectors=False,
                )
                for record in records:
                    payload = record.payload or {}
                    try:
                        keyword_results.append(
                            VectorSearchResult(
                                point_id=str(record.id),
                                document_id=str(payload["document_id"]),
                                version_id=str(payload["version_id"]),
                                chunk_index=int(payload["chunk_index"]),
                                file_name=str(payload["file_name"]),
                                chunk_text=str(payload["chunk_text"]),
                                page=None if payload.get("page") is None else int(payload["page"]),
                                score=1.0,
                                sheet_name=payload.get("sheet_name"),
                                row_index=payload.get("row_index"),
                                parent_id=payload.get("parent_id"),
                                parent_text=payload.get("parent_text"),
                            )
                        )
                    except (KeyError, TypeError, ValueError):
                        continue
            except Exception:
                keyword_results = []

        if not keyword_results:
            return dense_results
        if not dense_results:
            return keyword_results

        # 3. Reciprocal Rank Fusion (RRF)
        scores: dict[str, float] = {}
        doc_map: dict[str, VectorSearchResult] = {}

        for rank, item in enumerate(dense_results, start=1):
            scores[item.point_id] = scores.get(item.point_id, 0.0) + (1.0 / (rrf_k + rank))
            doc_map[item.point_id] = item

        for rank, item in enumerate(keyword_results, start=1):
            scores[item.point_id] = scores.get(item.point_id, 0.0) + (1.0 / (rrf_k + rank))
            if item.point_id not in doc_map:
                doc_map[item.point_id] = item

        sorted_ids = sorted(scores.keys(), key=lambda pid: scores[pid], reverse=True)[:limit]

        fused: list[VectorSearchResult] = []
        for pid in sorted_ids:
            orig = doc_map[pid]
            fused.append(
                VectorSearchResult(
                    point_id=orig.point_id,
                    document_id=orig.document_id,
                    version_id=orig.version_id,
                    chunk_index=orig.chunk_index,
                    file_name=orig.file_name,
                    chunk_text=orig.chunk_text,
                    score=float(scores[pid]),
                    page=orig.page,
                    sheet_name=orig.sheet_name,
                    row_index=orig.row_index,
                    parent_id=orig.parent_id,
                    parent_text=orig.parent_text,
                )
            )
        return fused

    def count(self, filters: VectorFilter) -> int:
        try:
            if not self._client.collection_exists(self.collection_name):
                return 0
            result = self._client.count(
                collection_name=self.collection_name,
                count_filter=self._to_qdrant_filter(filters),
                exact=True,
            )
            return int(result.count)
        except Exception as exc:
            raise VectorIndexError("Không thể đếm vectors trong Qdrant") from exc

    def delete(self, filters: VectorFilter) -> None:
        if filters.is_empty:
            raise ValueError("Từ chối delete không có filter")
        try:
            if not self._client.collection_exists(self.collection_name):
                return
            self._client.delete(
                collection_name=self.collection_name,
                points_selector=self._to_qdrant_filter(filters),
                wait=True,
            )
        except Exception as exc:
            raise VectorIndexError("Không thể delete vectors khỏi Qdrant") from exc

__all__ = [
    "QdrantVectorIndex",
    "VectorCollectionMismatchError",
    "VectorConflictError",
    "VectorIndexError",
]
