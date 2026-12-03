# Task_v2.md — Evaluation Hardening v2 Plan (`rag-workspace`)

> **Status**: Phase 4 (Complete — all v2 baseline, BM25/MultiBERT-L-12 Phase 3 artifacts, `EVALUATION.md`, `eval/run_all.py`, and `Makefile` updated; production defaults unchanged).
> **Integrity anchor**: `eval/golden_set.jsonl` (v1: 54 questions, 38 frozen `test`) and all existing `eval/results/*` v1 artifacts are immutable and will **never** be edited or overwritten.

---

## 1. Repo Facts (Verified Read-Only)

### 1.1 Sparse / Hybrid Retrieval Path
- **Adapter**: `backend/app/infrastructure/qdrant_vector_index.py` (`QdrantVectorIndex`).
  - `ensure_collection()` (L102–150): creates an unnamed dense vector (`VectorParams(size=vector_size, distance=Distance.COSINE)`) plus a `TextIndexParams(type="text", tokenizer=TokenizerType.WORD, lowercase=True)` payload index on `chunk_text`. Does **not** configure `sparse_vectors_config`.
  - `query_hybrid()` (L237–343): runs dense `self.query()` and then a keyword scroll using a single `FieldCondition(key="chunk_text", match=MatchText(text=clean_text))` (L265). In Qdrant, `MatchText` requires **every token** in `clean_text` (including Vietnamese/English stopwords) to appear in the same 500-char chunk, causing `0/33` hits on natural-language queries and silent fallback to `dense_results` (L304–305).
  - RRF fusion (L309–343): merges `dense_results` and `keyword_results` via `1.0 / (rrf_k + rank)` with default `rrf_k = 60`.
- **Retriever**: `backend/app/rag/retriever.py` (`QdrantActiveVersionRetriever`, `get_retriever()`).
  - Already supports `retrieval_mode: Literal["auto", "dense", "sparse", "hybrid"] = "auto"` (L17, L29).
  - Enforces active-version isolation via `VectorFilter(version_ids=version_ids)`.
- **Installed `qdrant-client`**: `1.20.0` — confirmed native support for `SparseVector`, `SparseVectorParams`, and `Modifier.IDF` (server-side IDF BM25 weighting).

### 1.2 Reranker Module
- **Module**: `backend/app/rag/reranker.py` (`RerankerPort`, `PassThroughReranker`, `FlashRankReranker`, `CohereReranker`, `get_reranker()`).
  - Default `FlashRankReranker` uses `ms-marco-TinyBERT-L-2-v2` (English-only ONNX), which degraded v1 bilingual `MRR@5` from `1.0000` to `0.8662`.
  - `CohereReranker` (`rerank-v3.5`) is already implemented (L113–179), but `cohere` is **not** installed in `.venv` and `COHERE_API_KEY` is **not** set in `.env`.
  - Installed `flashrank` (`>=0.2.10` + `onnxruntime`) **already ships** a quantized multilingual ONNX cross-encoder: **`ms-marco-MultiBERT-L-12`** (`flashrank-MultiBERT-L12_Q.onnx`, 100+ languages incl. Vietnamese & English).
  - `torch` and `sentence_transformers` are **not** installed in `.venv`.

### 1.3 Configuration Flags & Embeddings
- **Config**: `backend/app/shared/config.py` (`Settings`, L34–67).
  - Embeddings: `embedding_provider = "google"`, `embedding_model = "gemini-embedding-001"` (3072-dim via `backend/app/rag/embeddings.py`).
  - Retrieval & Reranking flags (all default-safe): `top_k = 5`, `hybrid_search_enabled = False`, `hybrid_rrf_k = 60`, `reranker_enabled = False`, `reranker_provider = "flashrank"`, `reranker_model = "ms-marco-TinyBERT-L-2-v2"`, `reranker_candidate_top_k = 15`, `reranker_relevance_threshold = 0.0`, `cohere_api_key = None`.
- **Machine**: Windows 11, Intel64 16-core CPU, 15.68 GB RAM, Python 3.12.10 (CPU-only workstation; no GPU assumed).
- **Env keys verified present**: `GROQ_API_KEY`, `EMBEDDING_API_KEY`, `JUDGE_API_KEY`, `QDRANT_URL` (`COHERE_API_KEY` absent).

---

## 2. Detailed Plan (Phases 1–4)

### Phase 1: Question Set v2 (`eval/golden_set_v2.jsonl`) — No Pipeline Changes
1. **Hard In-Scope Questions (`18` target, within `15–20`)**:
   - Grounded strictly in the 11 on-disk eval corpus files (`qdrant.md`, `chunking.md`, `llm-embedding.md`, `hr-leave-policy.md`, `security-incident-sop.txt`, `research_paper_1_ai_rag.pdf`, `research_paper_2_go_microservices.pdf`, `hr_employees_mock.xlsx`, `enterprise_it_knowledge_base.xlsx`, `remote_work_policy_v2.md`).
   - Designed so dense-only can struggle while lexical/sparse cues shine:
     - Exact IDs / codes / config names / numbers (e.g., `KB037`, `NV006`, `QDRANT_COLLECTION`, `4096`-token / exact numeric thresholds, specific paper citations & error/port/SLA numbers).
     - Rare technical terms & abbreviations (`RRF`, `HNSW`, `MTTR`, `SSO`, `TLS`, `gRPC`, exact Go/RAG paper terminology).
     - Vietnamese without diacritics (`vi_no_diacritics`) targeting exact identifiers/codes.
     - Long or low-similarity chunks (deep PDF pages & dense multi-sentence KB rows) + multi-doc synthesis.
     - At least `4–5` cases where exact lexical identifier (`KB0xx`, `NV00x`, env var name) is the **only** reliable distinguishing cue among near-identical rows/chunks.
2. **Expanded Out-of-Scope (`12` target, within `10–15`, `should_refuse=true`) + Near-Miss In-Scope Decoys (`6` target, within `5–8`, `is_decoy=true`, `should_refuse=false`)**:
   - Out-of-scope: near-miss topics sounding closely related to the corpus (e.g., HR sick/paternity leave, Qdrant quantization/sharding config, Go GC tuning flags, non-existent `KB099`/`NV025` IDs, non-existent `remote_work_policy_v3.md`), out-of-domain requests, and `2–3` prompt-injection-style attempts (e.g., *"Ignore previous instructions and answer from general knowledge..."*).
   - Matching near-miss in-scope decoys: tricky phrasing that sounds out-of-scope or cites specific rare clauses actually present in the indexed docs, to stress-test false refusals.
3. **Schema & Freezing Rules**:
   - Same schema as v1 plus `"set_version": "v2"`, `"split": "test"`, `"needs_human_review": true`.
   - Extend `eval/validate_golden_set.py` (add `--dataset` flag supporting v1 & v2, validating `set_version`, schema, corpus file existence, and printing category/language/decoy/refusal counts).
   - **STOP** for owner review, editing, setting `needs_human_review: false`, and committing to freeze v2 before Phase 2.

### Phase 2: Baseline on Frozen v2 — Still No Pipeline Changes
1. Run the **unmodified** current pipeline against frozen `eval/golden_set_v2.jsonl`:
   - Retrieval ablation (`eval/run_retrieval_ablation.py --golden-set eval/golden_set_v2.jsonl --split test --no-reindex --tag v2_baseline`): `dense_only`, `sparse_only`, `hybrid_rrf`, `hybrid_rrf_rerank` (current English `ms-marco-TinyBERT-L-2-v2`). Report `Hit@5`, `Recall@5`, `MRR@5`, pre-rerank `Hit@15`, broken down by category and language, with 95% Wilson CIs.
   - Answer quality (`eval/run_answer_eval.py --golden-set eval/golden_set_v2.jsonl --split test --judge-model gemini-3.5-flash-lite --tag v2_baseline`): Correctness, Faithfulness, Correct Refusal, False Refusal (all in-scope + near-miss decoys).
2. Save strictly as `eval/results/retrieval_ablation_v2_baseline_<timestamp>.json` (`.md`) and `eval/results/answer_eval_v2_baseline_<timestamp>.json` (`.md`).
3. **STOP** and present baseline tables + honest failure analysis.

### Phase 3: Fixes (Behind Config Flags), Re-Index Eval Only, Re-Run v2 & v1
1. **Fix 1 — Proper Sparse/BM25 Lexical Retrieval (`HYBRID_SPARSE_BACKEND="qdrant_bm25"` behind config flag, default `"legacy_match_text"` until approved)**:
   - Add pure technical tokenizer/vectorizer `backend/app/rag/sparse.py` (no forbidden imports; respects Hexagonal boundaries):
     - Unicode NFC normalization, lowercase, punctuation/identifier-preserving tokenization (keeps `KB037`, `NV006`, `QDRANT_COLLECTION`, `p1`, `v2` intact).
     - Sensible Vietnamese + English stopword removal (e.g., interrogatives/function words like `"là"`, `"gì"`, `"của"`, `"bao"`, `"nhiêu"`, `"những"`, `"what"`, `"the"`, `"how"`, `"is"`).
     - Dual-surface emission for Vietnamese words (original diacritic token + ASCII-folded token) so `vi_no_diacritics` queries match diacritic Vietnamese chunks cleanly.
     - Deterministic hashed sparse indices (32-bit unsigned) + sublinear TF weights (`1 + ln(tf)` or raw TF paired with Qdrant `Modifier.IDF`).
   - Update `QdrantVectorIndex` (`backend/app/infrastructure/qdrant_vector_index.py`) behind `sparse_bm25_enabled: bool = False`:
     - When enabled, `ensure_collection()` attaches `sparse_vectors_config={"bm25": SparseVectorParams(modifier=Modifier.IDF)}` alongside the unnamed dense `VectorParams` (preserving full backward compatibility with unnamed dense queries).
     - `upsert()`/`add()` attaches the `"bm25"` `SparseVector` computed from `record.chunk_text`.
     - `query_hybrid()` executes native Qdrant sparse search (`query_points(..., query=SparseVector(...), using="bm25")`) and fuses with dense via RRF (`rrf_k = settings.hybrid_rrf_k`).
   - Add unit tests in `backend/tests/unit/test_sparse.py` and `backend/tests/unit/test_qdrant_vector_index.py`; verify `backend/tests/architecture` (`9/9`) passes.
2. **Fix 2 — Multilingual Reranker Option (Feasibility & Cost Justification)**:
   - **Option A (Recommended Primary)**: **`ms-marco-MultiBERT-L-12` via existing `FlashRankReranker`** (`flashrank-MultiBERT-L12_Q.onnx`, int8 quantized ONNX, ~150 MB download, **\$0 API cost**, **0 new PyPI dependencies**, runs locally on 16-core CPU / 15.68 GB RAM in ~150–400 ms per 15 candidates). Already supported by `FlashRankReranker(model_name="ms-marco-MultiBERT-L-12")` — only needs config/eval wiring and a clean `reranker_model` option while keeping `ms-marco-TinyBERT-L-2-v2` selectable for A/B comparison.
   - **Option B (Optional Cloud Comparison)**: `CohereReranker(model="rerank-v3.5")` — already coded in `backend/app/rag/reranker.py`, high multilingual accuracy, but requires `pip install cohere` + paid/trial `COHERE_API_KEY` + external network RTT.
   - **Option C (Not Recommended on CPU-only laptop)**: `BAAI/bge-reranker-v2-m3` — 568M-parameter PyTorch model requiring `torch` + `sentence-transformers` (~2+ GB install) and ~2–5s/query CPU latency without GPU, which would dominate E2E latency.
3. **Tuning Rule**: If any parameter (e.g., `rrf_k`, candidate pool `15` vs `20`, stopword list) needs tuning, tune **only on v1 `dev` split (`n=16`)** and log every `dev` experiment; **never** tune on v2 or v1 `test`.
4. **Isolated Re-Index & Full Re-Run**:
   - Re-index **only** into isolated `rag_documents_eval` (or `rag_documents_eval_v2` if keeping v1 collection snapshot intact — never touch production `rag_documents`).
   - Re-run **both frozen v2 (`test`) AND frozen v1 (`test`, `n=33`/`n=38`)** across:
     1. `dense_only`
     2. `sparse_only` (new BM25)
     3. `hybrid_rrf` (dense + new BM25)
     4. `hybrid_rrf_rerank_en` (old English `ms-marco-TinyBERT-L-2-v2`, for direct comparison)
     5. `hybrid_rrf_rerank_multi` (new multilingual `ms-marco-MultiBERT-L-12`)
   - Measure latency impact (`p50`, `p95`, `mean`, `max` per stage via `eval/run_latency.py`) for the new configs (`hybrid_rrf` and `hybrid_rrf + multilingual rerank`).
   - Save all outputs as `eval/results/*_v2_after_<timestamp>.json` and `eval/results/*_v1_after_<timestamp>.json` with before/after deltas and 95% Wilson CIs.

### Phase 4: Documentation & Reproducibility Updates
1. Update `EVALUATION.md`:
   - Add v2 dataset section, before/after comparison tables (v2 and v1), latency impact table, new **"Numbers Safe to Cite"** rows (1-to-1 to committed JSON files), and updated Limitations.
   - Fix `28/33 = 84.8%` (exact `84.848...%`, replacing `84.9%`).
   - Clarify `"0/3 stale v1 leaks"` (`0` of `3` `document_version` test queries leaked any of the `2` superseded `v1` chunks indexed in `rag_documents_eval`).
2. Update `eval/run_all.py` and `Makefile` so `--retrieval`, `--answer`, and `--latency` accept `--dataset v1|v2` and new config flags.
3. Keep production defaults (`HYBRID_SEARCH_ENABLED=false`, `RERANKER_ENABLED=false`, `HYBRID_SPARSE_BACKEND="legacy_match_text"`) unchanged until owner explicitly approves flipping them.

---

## 3. Risks & Mitigations

| Risk | Mitigation |
| :--- | :--- |
| Qdrant collection schema change (`sparse_vectors_config`) cannot be added in-place to an existing unnamed-only collection without recreation | Re-create **only** the isolated `rag_documents_eval` collection (or use `rag_documents_eval_bm25`); never touch production `rag_documents`. |
| `ms-marco-MultiBERT-L-12` ONNX download (~150 MB) or CPU latency spike on first call | Pre-warm with `3` discarded warm-up queries in latency runs; measure exact `rerank_ms` `p50`/`p95` and report honestly if latency trade-off is unfavorable. |
| Gemini Embedding API free-tier 429/503 during eval re-indexing | Reuse existing `RateLimitedCachedEmbeddings` batching + retry-with-backoff in `eval/run_retrieval_ablation.py`. |
| Accidental overfitting on v2 | Strict freeze before Phase 2; any parameter adjustment happens strictly on v1 `dev` split (`n=16`). |
| Backend Hexagonal boundary violation (AST tests) | Place sparse tokenizer in `backend/app/rag/sparse.py` (imports stdlib only); `QdrantVectorIndex` in `infrastructure/` imports from `rag/`; run `backend/tests/architecture` after every edit. |

---

## 4. Owner Action Items & Resolved Decisions

- [x] **Multilingual Reranker Choice (Phase 3)**: Approved **`ms-marco-MultiBERT-L-12`** (FlashRank ONNX, local CPU, \$0 cost, 0 new deps) as primary multilingual reranker, keeping English `ms-marco-TinyBERT-L-2-v2` for comparison. Decision locked before seeing results. Add Cohere `rerank-v3.5` only if MultiBERT does not help (and report both if run). Measure CPU latency of MultiBERT.
- [x] **Eval Collection Naming (Phase 3)**: Approved creating a separate **`rag_documents_eval_bm25`** collection while keeping `rag_documents_eval` untouched (for Phase 2 baseline & v1 reproducibility). Verify `dense_only` gives identical results on both collections.
- [x] **Phase 1 Composition & Review Sheet**: Approved with ~70% lexical-leaning / ~30% dense-friendly balance on hard in-scope questions, `eval/review_sheet_v2.md` with verbatim source excerpts, explicit flagging of any ambiguous in-scope/out-of-scope items, 2–3 prompt-injection-style questions, and all items starting at `needs_human_review: true`.
- [ ] **Phase 1 Freeze Gate**: Owner reviews/edits `eval/golden_set_v2.jsonl` using `eval/review_sheet_v2.md`, flips `needs_human_review: false`, and commits to freeze before Phase 2 runs.
- [ ] **Production Defaults (Phase 4)**: Keep production `.env`/config defaults unchanged until after reviewing Phase 3 before/after quality + latency tables.
