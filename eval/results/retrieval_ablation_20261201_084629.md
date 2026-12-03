# Retrieval Ablation Report

- **Generated (UTC)**: `2026-12-01T08:46:29.490097+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Split**: `test` (`n=33` in-scope queries)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Collection**: `rag_documents_eval` | **Embedding**: `gemini-embedding-001` | **Reranker**: `ms-marco-TinyBERT-L-2-v2`

## Overall Retrieval Metrics

| Config | n | Hit@5 (95% Wilson CI) | Hit@15 (pre-rerank) | Recall@5 | MRR@5 | Stale v1 Leaks |
| :--- | ---: | :--- | :--- | ---: | ---: | ---: |
| `dense_only` | 33 | 100.0% (33/33) [89.6%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `sparse_only` | 33 | 0.0% (0/33) [0.0%, 10.4%] | — | 0.0000 | 0.0000 | 0 |
| `hybrid_rrf` | 33 | 100.0% (33/33) [89.6%, 100.0%] | — | 1.0000 | 1.0000 | 0 |
| `hybrid_rrf_rerank` | 33 | 97.0% (32/33) [84.7%, 99.5%] | 100.0% (33/33) | 0.9545 | 0.8662 | 0 |

## Breakdown by Category (Hit@5 / MRR@5)

| Category | Dense | Sparse | Hybrid RRF | Hybrid + Rerank |
| :--- | :--- | :--- | :--- | :--- |
| `ambiguous_underspecified` | 100.0% / 1.000 (n=3) | 0.0% / 0.000 (n=3) | 100.0% / 1.000 (n=3) | 66.7% / 0.417 (n=3) |
| `document_version` | 100.0% / 1.000 (n=3) | 0.0% / 0.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 1.000 (n=3) |
| `multi_doc_synthesis` | 100.0% / 1.000 (n=6) | 0.0% / 0.000 (n=6) | 100.0% / 1.000 (n=6) | 100.0% / 1.000 (n=6) |
| `multilingual_diacritics` | 100.0% / 1.000 (n=6) | 0.0% / 0.000 (n=6) | 100.0% / 1.000 (n=6) | 100.0% / 0.667 (n=6) |
| `single_doc_lookup` | 100.0% / 1.000 (n=10) | 0.0% / 0.000 (n=10) | 100.0% / 1.000 (n=10) | 100.0% / 1.000 (n=10) |
| `table_excel_content` | 100.0% / 1.000 (n=5) | 0.0% / 0.000 (n=5) | 100.0% / 1.000 (n=5) | 100.0% / 0.867 (n=5) |

## Breakdown by Language (Hit@5 / MRR@5)

| Language | Dense | Sparse | Hybrid RRF | Hybrid + Rerank |
| :--- | :--- | :--- | :--- | :--- |
| `en` | 100.0% / 1.000 (n=7) | 0.0% / 0.000 (n=7) | 100.0% / 1.000 (n=7) | 100.0% / 0.905 (n=7) |
| `vi` | 100.0% / 1.000 (n=23) | 0.0% / 0.000 (n=23) | 100.0% / 1.000 (n=23) | 95.7% / 0.866 (n=23) |
| `vi_no_diacritics` | 100.0% / 1.000 (n=3) | 0.0% / 0.000 (n=3) | 100.0% / 1.000 (n=3) | 100.0% / 0.778 (n=3) |

## Failure Cases by Config

- **`dense_only`**: 0/33 misses at Hit@5
- **`sparse_only`**: 33/33 misses at Hit@5 (vector-backend, active-version-filter, chunk-overlap, embedding-dim, single-hr-seniority-bonus, single-hr-probation-accrual, single-sop-p1-escalation, single-sop-api-key-revoke, single-rag-paper-too-much-context, single-go-paper-2015-book...)
- **`hybrid_rrf`**: 0/33 misses at Hit@5
- **`hybrid_rrf_rerank`**: 1/33 misses at Hit@5 (ambig-onboarding-lead-time)

## Analysis: Where Each Config Wins or Fails

1. **`dense_only` (`gemini-embedding-001`, 3072-dim) — Winner on multilingual & cross-lingual retrieval (`100.0% Hit@5`, `MRR@5 = 1.0000`)**:
   - Strong multilingual semantic alignment lets Vietnamese queries (including `vi_no_diacritics`) retrieve English PDF/Excel chunks and English queries retrieve Vietnamese docs at rank 1.
   - Zero stale `v1` leaks (`0/3`) confirm `QdrantActiveVersionRetriever`'s `version_id` payload filter isolates superseded versions in `rag_documents_eval`.
2. **`sparse_only` (Qdrant `MatchText` over `chunk_text`) — Fails on full-sentence queries (`0.0% Hit@5`)**:
   - `QdrantVectorIndex.query_hybrid()` issues a single `MatchText(key="chunk_text", text=clean_text)` filter (`TokenizerType.WORD`). In Qdrant, `MatchText` requires **every token** in the query string—including interrogative/stopword tokens like `"là"`, `"gì"`, `"bao nhiêu"`, `"according"`, `"what"`—to appear inside the same 500-character chunk, returning 0 hits for full natural-language questions.
   - Because `query_hybrid()` falls back to `dense_results` whenever `keyword_results` is empty, **`hybrid_rrf` produced identical results to `dense_only` (`100.0% Hit@5`, `MRR@5 = 1.0000`)** on full-sentence questions. True sparse/BM25 fusion (e.g., Qdrant sparse vectors or stopword-filtered `OR` token matching) is needed for `hybrid_rrf` to contribute lexical gains on natural-language queries.
3. **`hybrid_rrf_rerank` (`ms-marco-TinyBERT-L-2-v2`, `15 -> 5`) — Hurts cross-lingual & Vietnamese ranking (`97.0% Hit@5`, `MRR@5 = 0.8662`)**:
   - Pre-rerank candidates already achieved **`100.0% Hit@15` (`33/33`)**, so the candidate retriever found every gold document.
   - However, `ms-marco-TinyBERT-L-2-v2` is an English-only cross-encoder. On cross-lingual queries (`multi-lang-en-over-vn-leave`, `multi-lang-vn-over-en-rag-lewis`) and Vietnamese queries targeting English KB rows (`ambig-onboarding-lead-time`, `ambig-access-review-and-data-class`, `multi-lang-no-diacritics-docker-latest`), TinyBERT ranked Vietnamese lexical matches higher than the true English chunks, causing `ambig-onboarding-lead-time` to drop out of top 5 and lowering MRR by `0.1338`.
   - **Takeaway**: Keep `RERANKER_ENABLED=false` (or switch to a multilingual reranker such as Cohere `rerank-v3.5`) for Vietnamese/bilingual corpora.

