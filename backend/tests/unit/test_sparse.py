"""Unit tests for deterministic Vietnamese/English BM25 sparse vectorization & Qdrant hybrid BM25."""

from __future__ import annotations

import unittest
from uuid import uuid4

from qdrant_client import QdrantClient

from app.infrastructure.qdrant_vector_index import QdrantVectorIndex
from app.rag.sparse import (
    fold_vietnamese_ascii,
    text_to_sparse_vector,
    token_to_sparse_index,
    tokenize_for_bm25,
)
from app.rag.vector_index import VectorFilter, VectorRecord


class SparseTokenizerTests(unittest.TestCase):
    def test_preserves_technical_identifiers_and_codes(self) -> None:
        tokens = tokenize_for_bm25(
            "Check NV004, KB027, SOP-SEC-01, LLM_MODEL, CORP-NET, and arXiv:2312.10997."
        )
        for expected in ("nv004", "kb027", "sop-sec-01", "llm_model", "corp-net", "2312.10997"):
            self.assertIn(expected, tokens)

    def test_vietnamese_dual_tokenization_and_d_folding(self) -> None:
        self.assertEqual(fold_vietnamese_ascii("Đang thử việc phép năm"), "Dang thu viec phep nam")
        tokens = tokenize_for_bm25("Sự cố an toàn thông tin đường truyền")
        self.assertIn("sự", tokens)
        self.assertIn("su", tokens)
        self.assertIn("đường", tokens)
        self.assertIn("duong", tokens)

    def test_filters_basic_vietnamese_and_english_stopwords(self) -> None:
        tokens = tokenize_for_bm25("What is the Qdrant collection là gì bao nhiêu?")
        self.assertIn("qdrant", tokens)
        self.assertIn("collection", tokens)
        for sw in ("what", "is", "the", "là", "gì", "bao", "nhiêu"):
            self.assertNotIn(sw, tokens)

    def test_deterministic_blake2b_index_stability(self) -> None:
        idx1 = token_to_sparse_index("nv004")
        idx2 = token_to_sparse_index("nv004")
        self.assertEqual(idx1, idx2)
        self.assertGreaterEqual(idx1, 0)
        self.assertLessEqual(idx1, 0x7FFFFFFF)
        indices, values = text_to_sparse_vector("NV004 NV004 KB027")
        self.assertEqual(indices, sorted(set(indices)))
        self.assertEqual(len(indices), len(values))
        nv_pos = indices.index(token_to_sparse_index("nv004"))
        kb_pos = indices.index(token_to_sparse_index("kb027"))
        self.assertGreater(values[nv_pos], values[kb_pos])
        q_indices, q_values = text_to_sparse_vector("NV004 NV004 KB027", is_query=True)
        self.assertEqual(q_indices, indices)
        self.assertTrue(all(v == 1.0 for v in q_values))


class QdrantBm25HybridTests(unittest.TestCase):
    def test_qdrant_bm25_sparse_and_hybrid_retrieves_exact_id_over_similar_rows(self) -> None:
        client = QdrantClient(":memory:")
        index = QdrantVectorIndex(client, "test_bm25_eval", sparse_backend="qdrant_bm25")

        doc_hr = str(uuid4())
        ver_hr = str(uuid4())
        doc_sop = str(uuid4())
        ver_sop = str(uuid4())
        records = [
            VectorRecord(
                point_id=str(uuid4()),
                document_id=doc_hr,
                version_id=ver_hr,
                chunk_index=0,
                file_name="hr_employees_mock.xlsx",
                chunk_text="employee_id: NV001 | full_name: Nguyễn Minh Anh | role: HR Specialist",
                vector=[0.99, 0.10, 0.0, 0.0],
            ),
            VectorRecord(
                point_id=str(uuid4()),
                document_id=doc_hr,
                version_id=ver_hr,
                chunk_index=1,
                file_name="hr_employees_mock.xlsx",
                chunk_text="employee_id: NV004 | full_name: Phạm Hoàng Nam | role: Operations Lead",
                vector=[0.95, 0.12, 0.0, 0.0],
            ),
            VectorRecord(
                point_id=str(uuid4()),
                document_id=doc_sop,
                version_id=ver_sop,
                chunk_index=0,
                file_name="security-incident-sop.txt",
                chunk_text="SOP-SEC-01: Sự cố mức P1 phải phản hồi trong 15 phút và leo thang lên SOC Lead.",
                vector=[0.0, 0.0, 0.99, 0.10],
            ),
        ]
        index.upsert(records)

        # 1. Pure sparse BM25 finds exact NV004 even in a full Vietnamese sentence with stopwords
        sparse_hits = index.query_hybrid(
            query_text="Cho biết thông tin chi tiết của mã nhân viên NV004 là ai?",
            query_vector=None,
            limit=3,
            filters=VectorFilter(version_ids=(ver_hr, ver_sop)),
        )
        self.assertGreaterEqual(len(sparse_hits), 1)
        self.assertIn("NV004", sparse_hits[0].chunk_text)

        # 2. Diacriticless Vietnamese query matches diacritic SOP chunk via dual-tokenization
        nodia_hits = index.query_hybrid(
            query_text="su co muc p1 phan hoi bao nhieu phut",
            query_vector=None,
            limit=3,
            filters=VectorFilter(version_ids=(ver_hr, ver_sop)),
        )
        self.assertGreaterEqual(len(nodia_hits), 1)
        self.assertIn("SOP-SEC-01", nodia_hits[0].chunk_text)

        # 3. Hybrid RRF boosts NV004 above NV001 even when dense slightly favors NV001
        hybrid_hits = index.query_hybrid(
            query_text="Thông tin nhân viên NV004",
            query_vector=[0.99, 0.10, 0.0, 0.0],
            limit=3,
            filters=VectorFilter(version_ids=(ver_hr, ver_sop)),
        )
        self.assertGreaterEqual(len(hybrid_hits), 2)
        self.assertIn("NV004", hybrid_hits[0].chunk_text)


if __name__ == "__main__":
    unittest.main()
