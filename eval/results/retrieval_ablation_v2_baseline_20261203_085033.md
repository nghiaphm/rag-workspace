# Retrieval Ablation Report

- **Generated (UTC)**: `2026-12-03T08:50:33.690364+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Split**: `test` (`n=24` in-scope queries)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Collection**: `rag_documents_eval` | **Embedding**: `gemini-embedding-001` | **Reranker**: `ms-marco-TinyBERT-L-2-v2`

## Overall Retrieval Metrics

| Config | n | Hit@5 (95% Wilson CI) | Hit@15 (pre-rerank) | Recall@5 | MRR@5 | Stale v1 Leaks |
| :--- | ---: | :--- | :--- | ---: | ---: | ---: |
| `dense_only` | 24 | 100.0% (24/24) [86.2%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `sparse_only` | 24 | 0.0% (0/24) [0.0%, 13.8%] | — | 0.0000 | 0.0000 | 0 |
| `hybrid_rrf` | 24 | 100.0% (24/24) [86.2%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `hybrid_rrf_rerank` | 24 | 91.7% (22/24) [74.2%, 97.7%] | 100.0% (24/24) | 0.8750 | 0.8104 | 0 |

## Breakdown by Category (Hit@5 / MRR@5)

| Category | Dense | Sparse | Hybrid RRF | Hybrid + Rerank |
| :--- | :--- | :--- | :--- | :--- |
| `multi_doc_synthesis` | 100.0% / 1.000 (n=3) | 0.0% / 0.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) |
| `multilingual_diacritics` | 100.0% / 1.000 (n=2) | 0.0% / 0.000 (n=2) | 100.0% / 1.000 (n=2) | 100.0% / 1.000 (n=2) |
| `single_doc_lookup` | 100.0% / 1.000 (n=10) | 0.0% / 0.000 (n=10) | 100.0% / 1.000 (n=10) | 90.0% / 0.825 (n=10) |
| `table_excel_content` | 100.0% / 1.000 (n=9) | 0.0% / 0.000 (n=9) | 100.0% / 1.000 (n=9) | 88.9% / 0.689 (n=9) |

## Breakdown by Language (Hit@5 / MRR@5)

| Language | Dense | Sparse | Hybrid RRF | Hybrid + Rerank |
| :--- | :--- | :--- | :--- | :--- |
| `en` | 100.0% / 1.000 (n=8) | 0.0% / 0.000 (n=8) | 100.0% / 1.000 (n=8) | 87.5% / 0.812 (n=8) |
| `vi` | 100.0% / 1.000 (n=14) | 0.0% / 0.000 (n=14) | 100.0% / 1.000 (n=14) | 92.9% / 0.782 (n=14) |
| `vi_no_diacritics` | 100.0% / 1.000 (n=2) | 0.0% / 0.000 (n=2) | 100.0% / 1.000 (n=2) | 100.0% / 1.000 (n=2) |

## Breakdown by Cue Type (Hit@5 / MRR@5)

| Cue Type | Dense | Sparse | Hybrid RRF | Hybrid + Rerank |
| :--- | :--- | :--- | :--- | :--- |
| `lexical` | 100.0% / 1.000 (n=17) | 0.0% / 0.000 (n=17) | 100.0% / 1.000 (n=17) | 88.2% / 0.853 (n=17) |
| `semantic` | 100.0% / 1.000 (n=7) | 0.0% / 0.000 (n=7) | 100.0% / 1.000 (n=7) | 100.0% / 0.707 (n=7) |

## Failure Cases by Config

- **`dense_only`**: 0/24 misses at Hit@5
- **`sparse_only`**: 24/24 misses at Hit@5 (v2-lex-kb037-only-id, v2-lex-kb023-only-id, v2-lex-kb048-only-id, v2-lex-nv004-only-id, v2-lex-nv008-only-id, v2-lex-arxiv-2312-10997, v2-lex-sop-sec-01-code, v2-lex-env-llm-model-openrouter, v2-lex-splitter-class-name, v2-lex-corp-net-wifi...)
- **`hybrid_rrf`**: 0/24 misses at Hit@5
- **`hybrid_rrf_rerank`**: 2/24 misses at Hit@5 (v2-lex-splitter-class-name, v2-lex-corp-net-wifi)
