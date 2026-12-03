"""Tests for Qdrant cutover retrieval and source mapping."""

from unittest.mock import MagicMock
import unittest
from uuid import uuid4

from langchain_core.embeddings import Embeddings

from app.chat.pipeline import _to_source
from app.rag.retriever import QdrantActiveVersionRetriever, get_retriever
from app.rag.vector_index import VectorSearchResult
from tests._test_env import override_settings


class FakeEmbeddings(Embeddings):
    def embed_documents(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0]


class FakeRepository:
    def __init__(self, version_ids):
        self.version_ids = version_ids

    def list_active_version_ids(self):
        return list(self.version_ids)


class FakeVectorIndex:
    collection_name = "test"

    def __init__(self, result):
        self.result = result
        self.filters = None

    def query(self, query_vector, *, limit, filters=None):
        self.filters = filters
        return [self.result] if self.result.version_id in filters.version_ids else []


class QdrantRetrieverTests(unittest.TestCase):
    def setUp(self):
        self.document_id = str(uuid4())
        self.active_version_id = str(uuid4())
        self.result = VectorSearchResult(
            point_id=str(uuid4()),
            document_id=self.document_id,
            version_id=self.active_version_id,
            chunk_index=2,
            file_name="paper.pdf",
            chunk_text="Grounded active-version text",
            score=0.91,
            page=3,
        )

    def test_retrieval_uses_mongodb_active_version_filter_and_preserves_metadata(self):
        index = FakeVectorIndex(self.result)
        retriever = QdrantActiveVersionRetriever(
            vector_index=index,
            embeddings=FakeEmbeddings(),
            repository=FakeRepository((self.active_version_id,)),
            top_k=5,
        )

        documents = retriever.invoke("active content")

        self.assertEqual(len(documents), 1)
        self.assertEqual(index.filters.version_ids, (self.active_version_id,))
        self.assertEqual(documents[0].metadata["version_id"], self.active_version_id)
        self.assertEqual(documents[0].metadata["chunk_id"], self.result.point_id)
        self.assertEqual(documents[0].metadata["page"], 3)
        source = _to_source(documents[0])
        self.assertEqual(source["document_id"], self.document_id)
        self.assertEqual(source["version_id"], self.active_version_id)

    def test_no_active_versions_returns_no_results_without_vector_query(self):
        index = FakeVectorIndex(self.result)
        retriever = QdrantActiveVersionRetriever(
            vector_index=index,
            embeddings=FakeEmbeddings(),
            repository=FakeRepository(()),
        )

        self.assertEqual(retriever.invoke("anything"), [])
        self.assertIsNone(index.filters)

    def test_explicit_versions_isolate_evaluation_from_application_scope(self):
        eval_version = self.active_version_id
        retriever = QdrantActiveVersionRetriever(
            vector_index=FakeVectorIndex(self.result),
            embeddings=FakeEmbeddings(),
            active_version_ids=(eval_version,),
            repository=FakeRepository((str(uuid4()),)),
        )

        documents = retriever.invoke("eval")

        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].metadata["version_id"], eval_version)

    def test_retrieval_mode_toggles_dense_sparse_and_hybrid_without_breaking_default(self):
        mock_index = MagicMock()
        mock_index.query.return_value = [self.result]
        mock_index.query_hybrid.return_value = [self.result]
        mock_embeddings = MagicMock()
        mock_embeddings.embed_query.return_value = [0.25, 0.75]

        # 1. sparse mode skips embed_query and passes query_vector=None
        sparse_ret = get_retriever(
            vector_index=mock_index,
            active_version_ids=(self.active_version_id,),
            retrieval_mode="sparse",
            top_k=5,
        )
        sparse_docs = sparse_ret.invoke("active content")
        self.assertEqual(len(sparse_docs), 1)
        mock_index.query_hybrid.assert_called_once()
        self.assertIsNone(mock_index.query_hybrid.call_args.kwargs["query_vector"])

        # 2. hybrid mode overrides settings.hybrid_search_enabled=False
        mock_index.reset_mock()
        with override_settings(hybrid_search_enabled=False):
            hybrid_ret = get_retriever(
                vector_index=mock_index,
                embeddings=mock_embeddings,
                active_version_ids=(self.active_version_id,),
                retrieval_mode="hybrid",
                top_k=5,
            )
            hybrid_docs = hybrid_ret.invoke("active content")
            self.assertEqual(len(hybrid_docs), 1)
            mock_embeddings.embed_query.assert_called_once()
            mock_index.query_hybrid.assert_called_once()
            self.assertEqual(mock_index.query_hybrid.call_args.kwargs["query_vector"], [0.25, 0.75])

        # 3. dense mode overrides settings.hybrid_search_enabled=True
        mock_index.reset_mock()
        mock_embeddings.reset_mock()
        with override_settings(hybrid_search_enabled=True):
            dense_ret = get_retriever(
                vector_index=mock_index,
                embeddings=mock_embeddings,
                active_version_ids=(self.active_version_id,),
                retrieval_mode="dense",
                top_k=5,
            )
            dense_docs = dense_ret.invoke("active content")
            self.assertEqual(len(dense_docs), 1)
            mock_index.query.assert_called_once()
            mock_index.query_hybrid.assert_not_called()

        # 4. invalid mode rejected
        with self.assertRaises(ValueError):
            QdrantActiveVersionRetriever(
                vector_index=mock_index,
                embeddings=mock_embeddings,
                active_version_ids=(self.active_version_id,),
                retrieval_mode="invalid_mode",  # type: ignore[arg-type]
            )


if __name__ == "__main__":
    unittest.main()
