# Retrieval Ablation Report

- **Generated (UTC)**: `2026-12-03T09:23:01.838599+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Split**: `test` (`n=33` in-scope queries)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Collection**: `rag_documents_eval_bm25` | **Embedding**: `gemini-embedding-001` | **Reranker**: `ms-marco-TinyBERT-L-2-v2`

## Overall Retrieval Metrics

| Config | n | Hit@5 (95% Wilson CI) | Hit@15 (pre-rerank) | Recall@5 | MRR@5 | Stale v1 Leaks |
| :--- | ---: | :--- | :--- | ---: | ---: | ---: |
| `dense_only` | 33 | 100.0% (33/33) [89.6%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `sparse_only` | 33 | 81.8% (27/33) [65.6%, 91.4%] | — | 0.7727 | 0.8182 | 0 |
| `hybrid_rrf` | 33 | 100.0% (33/33) [89.6%, 100.0%] | — | 1.0000 | 0.9646 | 0 |
| `hybrid_rrf_rerank` | 33 | 75.8% (25/33) [59.0%, 87.2%] | 100.0% (33/33) | 0.6818 | 0.7424 | 0 |
| `hybrid_rrf_rerank_multi` | 33 | 75.8% (25/33) [59.0%, 87.2%] | 100.0% (33/33) | 0.6818 | 0.7071 | 0 |

## Breakdown by Category (Hit@5 / MRR@5)

| Category | `dense_only` | `sparse_only` | `hybrid_rrf` | `hybrid_rrf_rerank` | `hybrid_rrf_rerank_multi` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `ambiguous_underspecified` | 100.0% / 1.000 (n=3) | 33.3% / 0.333 (n=3) | 100.0% / 0.778 (n=3) | 33.3% / 0.333 (n=3) | 33.3% / 0.333 (n=3) |
| `document_version` | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) |
| `multi_doc_synthesis` | 100.0% / 1.000 (n=6) | 100.0% / 1.000 (n=6) | 100.0% / 1.000 (n=6) | 100.0% / 0.917 (n=6) | 100.0% / 0.722 (n=6) |
| `multilingual_diacritics` | 100.0% / 1.000 (n=6) | 66.7% / 0.667 (n=6) | 100.0% / 0.917 (n=6) | 33.3% / 0.333 (n=6) | 33.3% / 0.333 (n=6) |
| `single_doc_lookup` | 100.0% / 1.000 (n=10) | 100.0% / 1.000 (n=10) | 100.0% / 1.000 (n=10) | 100.0% / 1.000 (n=10) | 100.0% / 1.000 (n=10) |
| `table_excel_content` | 100.0% / 1.000 (n=5) | 60.0% / 0.600 (n=5) | 100.0% / 1.000 (n=5) | 60.0% / 0.600 (n=5) | 60.0% / 0.600 (n=5) |

## Breakdown by Language (Hit@5 / MRR@5)

| Language | `dense_only` | `sparse_only` | `hybrid_rrf` | `hybrid_rrf_rerank` | `hybrid_rrf_rerank_multi` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `en` | 100.0% / 1.000 (n=7) | 85.7% / 0.857 (n=7) | 100.0% / 1.000 (n=7) | 85.7% / 0.857 (n=7) | 85.7% / 0.786 (n=7) |
| `vi` | 100.0% / 1.000 (n=23) | 78.3% / 0.783 (n=23) | 100.0% / 0.949 (n=23) | 73.9% / 0.717 (n=23) | 73.9% / 0.688 (n=23) |
| `vi_no_diacritics` | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) | 66.7% / 0.667 (n=3) | 66.7% / 0.667 (n=3) |

## Failure Cases by Config

- **`dense_only`**: 0/33 misses at Hit@5
- **`sparse_only`**: 6/33 misses at Hit@5 (table-hr-highest-paid-engineer, table-hr-resigned-employee, multi-lang-en-over-vn-leave, multi-lang-vn-over-en-rag-lewis, ambig-onboarding-lead-time, ambig-access-review-and-data-class)
- **`hybrid_rrf`**: 0/33 misses at Hit@5
- **`hybrid_rrf_rerank`**: 8/33 misses at Hit@5 (table-hr-highest-paid-engineer, table-hr-resigned-employee, multi-lang-no-diacritics-docker-latest, multi-lang-en-over-vn-leave, multi-lang-vn-over-en-backup, multi-lang-vn-over-en-rag-lewis, ambig-onboarding-lead-time, ambig-access-review-and-data-class)
- **`hybrid_rrf_rerank_multi`**: 8/33 misses at Hit@5 (table-hr-highest-paid-engineer, table-hr-resigned-employee, multi-lang-no-diacritics-docker-latest, multi-lang-en-over-vn-leave, multi-lang-vn-over-en-backup, multi-lang-vn-over-en-rag-lewis, ambig-onboarding-lead-time, ambig-access-review-and-data-class)
