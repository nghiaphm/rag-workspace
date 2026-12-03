"""Clone isolated `rag_documents_eval` points into `rag_documents_eval_bm25` with BM25 sparse vectors.

- Read-only on `rag_documents_eval` (never mutates it; never touches production `rag_documents`).
- Preserves exact point IDs, payloads, and 3072-dim dense vectors (`109 active + 2 superseded v1 = 111`).
- Attaches deterministic `bm25` `SparseVector` (`Modifier.IDF`) via `QdrantVectorIndex(..., sparse_backend='qdrant_bm25')`.
- Verifies exact chunk counts and `dense_only` top-5 parity between both collections.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.infrastructure.qdrant import QdrantConnection  # noqa: E402
from app.infrastructure.qdrant_vector_index import QdrantVectorIndex  # noqa: E402
from app.rag.vector_index import VectorFilter, VectorRecord  # noqa: E402

FORBIDDEN = frozenset({"rag_documents"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Create rag_documents_eval_bm25 with dense + BM25 sparse vectors.")
    parser.add_argument("--source", default="rag_documents_eval")
    parser.add_argument("--target", default="rag_documents_eval_bm25")
    parser.add_argument("--recreate", action="store_true", help="Drop and recreate target collection if it exists.")
    args = parser.parse_args()

    if args.target.strip().lower() in FORBIDDEN or args.source.strip().lower() in FORBIDDEN:
        raise ValueError("Refusing to touch production collection 'rag_documents'.")

    conn = QdrantConnection()
    status = conn.connect()
    if not status.ok or conn.client is None:
        raise RuntimeError(f"Qdrant connection failed: {status.code} ({status.message})")

    try:
        client = conn.client
        if not client.collection_exists(args.source):
            raise RuntimeError(f"Source eval collection '{args.source}' does not exist.")

        # Scroll all points from source collection
        all_points = []
        offset = None
        while True:
            pts, offset = client.scroll(
                collection_name=args.source,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=True,
            )
            all_points.extend(pts)
            if offset is None:
                break

        print(f"Read {len(all_points)} points from '{args.source}'.")

        records: list[VectorRecord] = []
        v1_count = 0
        for pt in all_points:
            pl = pt.payload or {}
            vec = pt.vector
            if isinstance(vec, dict):
                vec = vec.get("")
            assert isinstance(vec, list) and vec, f"Missing dense vector on point {pt.id}"
            if "remote_work_policy_v1" in str(pl.get("file_name", "")):
                v1_count += 1
            records.append(
                VectorRecord(
                    point_id=str(pt.id),
                    document_id=str(pl["document_id"]),
                    version_id=str(pl["version_id"]),
                    chunk_index=int(pl["chunk_index"]),
                    file_name=str(pl["file_name"]),
                    chunk_text=str(pl["chunk_text"]),
                    vector=list(vec),
                    page=None if pl.get("page") is None else int(pl["page"]),
                    sheet_name=pl.get("sheet_name"),
                    row_index=pl.get("row_index"),
                    parent_id=pl.get("parent_id"),
                    parent_text=pl.get("parent_text"),
                )
            )

        if args.recreate and client.collection_exists(args.target):
            client.delete_collection(args.target)

        target_index = QdrantVectorIndex(client, args.target, sparse_backend="qdrant_bm25")
        target_index.upsert(records)

        src_count = client.count(collection_name=args.source, exact=True).count
        tgt_count = client.count(collection_name=args.target, exact=True).count
        print(
            f"Count verification: source={src_count}, target={tgt_count} "
            f"(active={tgt_count - v1_count}, superseded_v1={v1_count})"
        )
        assert src_count == tgt_count, f"Mismatch: {src_count} != {tgt_count}"

        # Verify dense_only top-5 parity using 5 sample vectors from the collection itself
        src_index = QdrantVectorIndex(client, args.source, sparse_backend="legacy_match_text")
        active_vids = tuple(
            sorted({r.version_id for r in records if "remote_work_policy_v1" not in r.file_name})
        )
        flt = VectorFilter(version_ids=active_vids)
        sample_indices = [0, len(records) // 4, len(records) // 2, (3 * len(records)) // 4, len(records) - 1]
        mismatches = 0
        for si in sample_indices:
            qvec = list(records[si].vector)
            r_src = [x.point_id for x in src_index.query(qvec, limit=5, filters=flt)]
            r_tgt = [x.point_id for x in target_index.query(qvec, limit=5, filters=flt)]
            if r_src != r_tgt:
                mismatches += 1
                print(f"  [MISMATCH] sample={si}: src={r_src} vs tgt={r_tgt}")
        print(f"Dense-only top-5 parity check across {len(sample_indices)} vectors: mismatches={mismatches}")
        assert mismatches == 0, f"Dense parity check failed with {mismatches} mismatches"

        # Quick sanity check: sparse BM25 query for NV004 on target collection
        nv004_hits = target_index.query_hybrid(
            query_text="Cho biết thông tin chi tiết của mã nhân viên NV004",
            query_vector=None,
            limit=3,
            filters=flt,
        )
        print(
            "BM25 sanity check (NV004):",
            [(h.file_name, h.row_index, round(h.score, 4), "NV004" in h.chunk_text) for h in nv004_hits],
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
