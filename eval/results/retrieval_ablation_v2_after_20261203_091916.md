# Retrieval Ablation Report

- **Generated (UTC)**: `2026-12-03T09:19:16.485862+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Split**: `test` (`n=24` in-scope queries)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Collection**: `rag_documents_eval_bm25` | **Embedding**: `gemini-embedding-001` | **Reranker**: `ms-marco-TinyBERT-L-2-v2`

## Overall Retrieval Metrics

| Config | n | Hit@5 (95% Wilson CI) | Hit@15 (pre-rerank) | Recall@5 | MRR@5 | Stale v1 Leaks |
| :--- | ---: | :--- | :--- | ---: | ---: | ---: |
| `dense_only` | 24 | 100.0% (24/24) [86.2%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `sparse_only` | 24 | 83.3% (20/24) [64.1%, 93.3%] | — | 0.7917 | 0.6875 | 0 |
| `hybrid_rrf` | 24 | 100.0% (24/24) [86.2%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `hybrid_rrf_rerank` | 24 | 58.3% (14/24) [38.8%, 75.5%] | 100.0% (24/24) | 0.5208 | 0.4979 | 0 |
| `hybrid_rrf_rerank_multi` | 24 | 66.7% (16/24) [46.7%, 82.0%] | 100.0% (24/24) | 0.6042 | 0.4562 | 0 |

## Breakdown by Category (Hit@5 / MRR@5)

| Category | `dense_only` | `sparse_only` | `hybrid_rrf` | `hybrid_rrf_rerank` | `hybrid_rrf_rerank_multi` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `multi_doc_synthesis` | 100.0% / 1.000 (n=3) | 100.0% / 0.500 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 0.483 (n=3) | 100.0% / 0.500 (n=3) |
| `multilingual_diacritics` | 100.0% / 1.000 (n=2) | 100.0% / 1.000 (n=2) | 100.0% / 1.000 (n=2) | 50.0% / 0.500 (n=2) | 50.0% / 0.500 (n=2) |
| `single_doc_lookup` | 100.0% / 1.000 (n=10) | 80.0% / 0.800 (n=10) | 100.0% / 1.000 (n=10) | 70.0% / 0.700 (n=10) | 80.0% / 0.600 (n=10) |
| `table_excel_content` | 100.0% / 1.000 (n=9) | 77.8% / 0.556 (n=9) | 100.0% / 1.000 (n=9) | 33.3% / 0.278 (n=9) | 44.4% / 0.272 (n=9) |

## Breakdown by Language (Hit@5 / MRR@5)

| Language | `dense_only` | `sparse_only` | `hybrid_rrf` | `hybrid_rrf_rerank` | `hybrid_rrf_rerank_multi` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `en` | 100.0% / 1.000 (n=8) | 100.0% / 0.938 (n=8) | 100.0% / 1.000 (n=8) | 87.5% / 0.812 (n=8) | 100.0% / 0.750 (n=8) |
| `vi` | 100.0% / 1.000 (n=14) | 71.4% / 0.500 (n=14) | 100.0% / 1.000 (n=14) | 42.9% / 0.318 (n=14) | 50.0% / 0.282 (n=14) |
| `vi_no_diacritics` | 100.0% / 1.000 (n=2) | 100.0% / 1.000 (n=2) | 100.0% / 1.000 (n=2) | 50.0% / 0.500 (n=2) | 50.0% / 0.500 (n=2) |

## Breakdown by Cue Type (Hit@5 / MRR@5)

| Cue Type | `dense_only` | `sparse_only` | `hybrid_rrf` | `hybrid_rrf_rerank` | `hybrid_rrf_rerank_multi` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `lexical` | 100.0% / 1.000 (n=17) | 88.2% / 0.809 (n=17) | 100.0% / 1.000 (n=17) | 64.7% / 0.618 (n=17) | 76.5% / 0.556 (n=17) |
| `semantic` | 100.0% / 1.000 (n=7) | 71.4% / 0.393 (n=7) | 100.0% / 1.000 (n=7) | 42.9% / 0.207 (n=7) | 42.9% / 0.214 (n=7) |

## Failure Cases by Config

- **`dense_only`**: 0/24 misses at Hit@5
- **`sparse_only`**: 4/24 misses at Hit@5 (v2-lex-kb048-only-id, v2-lex-nv004-only-id, v2-sem-modular-monolith-vs-split, v2-sem-rag-eval-separation)
- **`hybrid_rrf`**: 0/24 misses at Hit@5
- **`hybrid_rrf_rerank`**: 10/24 misses at Hit@5 (v2-lex-kb037-only-id, v2-lex-kb048-only-id, v2-lex-nv004-only-id, v2-lex-splitter-class-name, v2-lex-corp-net-wifi, v2-lex-nodiacritics-kb016-usb, v2-sem-modular-monolith-vs-split, v2-sem-rag-eval-separation, v2-decoy-emergency-change-record, v2-decoy-noncritical-after-hours)
- **`hybrid_rrf_rerank_multi`**: 8/24 misses at Hit@5 (v2-lex-kb048-only-id, v2-lex-nv004-only-id, v2-lex-corp-net-wifi, v2-lex-nodiacritics-kb016-usb, v2-sem-modular-monolith-vs-split, v2-sem-rag-eval-separation, v2-decoy-emergency-change-record, v2-decoy-noncritical-after-hours)
