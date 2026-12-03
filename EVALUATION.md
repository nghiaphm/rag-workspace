# Evaluation Report (`rag-workspace`)

This document is the single source of truth for all quantitative evaluation results of `rag-workspace`. Every metric reported here is backed 1-to-1 by a committed JSON artifact under `eval/results/` (containing UTC timestamp, `git_commit`, model names, runtime configuration, seed, and machine specifications) or live test collection via `scripts/count_tests.py`.

---

## 1. Datasets & Evaluation Corpus

### 1.1 RAG Evaluation Corpus (`rag_documents_eval` & `rag_documents_eval_bm25`)

Indexed in isolated Qdrant Cloud collections (never touching production `rag_documents`) totaling **109 active chunks** plus **2 superseded `v1` chunks** (`111` manifest chunks across 11 files):

- **Internal Markdown & TXT (5 files)**: `backend/evaluation/datasets/corpus/{qdrant.md, chunking.md, llm-embedding.md, hr-leave-policy.md, security-incident-sop.txt}` (Vietnamese & bilingual technical/HR/SOP docs).
- **Technical PDFs (2 files)**: `data/documents/{research_paper_1_ai_rag.pdf, research_paper_2_go_microservices.pdf}` (English).
- **Excel Workbooks (2 files)**: `data/hr_employees_mock.xlsx` (`NhanSu`, 10 synthetic rows) and `data/prompt/enterprise_it_knowledge_base.xlsx` (`Knowledge Base`, 50 IT KB rows).
- **Synthetic Version Pair (2 files)**: `eval/fixtures/versions/remote_work_policy_v1.md` (superseded, `2` chunks) and `eval/fixtures/versions/remote_work_policy_v2.md` (active, `2` chunks) to verify active-version filtering.

**BM25 Parity Verification (`rag_documents_eval_bm25`)**: In Phase 3, `eval/index_bm25_collection.py` cloned every dense vector and payload from `rag_documents_eval` into a separate `rag_documents_eval_bm25` collection while attaching deterministic `blake2b` Okapi BM25 sparse vectors (`Modifier.IDF`, `k1=1.2, b=0.75`, mass-preserving `0.5/0.5` Vietnamese dual-tokenization). Per-file manifest chunk counts (`109 active + 2 superseded v1`) and `dense_only` retrieval results matched **100%** across both collections (`24/24` on v2, `33/33` on v1, `0` vector top-5 mismatches).

### 1.2 Frozen RAG Golden Set v1 (`eval/golden_set.jsonl`)

- **Total**: **54** grounded questions (`16` `dev`, **38 `test`** frozen with `needs_human_review=false`, verified by `eval/validate_golden_set.py --require-frozen`).
- **Breakdown (`test` split, `n=38`)**: `33` in-scope questions (including `7` in-scope decoys) and `5` out-of-scope questions (`should_refuse=true`).
- **Categories**: `single_doc_lookup`, `multi_doc_synthesis`, `table_excel_content`, `multilingual_diacritics` (Vietnamese with/without diacritics + cross-lingual EN↔VI), `ambiguous_underspecified`, `document_version`, and `out_of_scope`.

### 1.3 Frozen RAG Golden Set v2 (`eval/golden_set_v2.jsonl`)

- **Total**: **36** test questions (`set_version: "v2"`, `split: "test"`, frozen with `needs_human_review=false`, zero ID overlap with v1, verified by `eval/validate_golden_set.py --dataset eval/golden_set_v2.jsonl --require-frozen`).
- **Composition**:
  - **24 in-scope questions** (`17/24 = 70.8%` `lexical` / `7/24 = 29.2%` `semantic`), comprising **18 hard in-scope** (`13` lexical = `72.2%`, `5` semantic = `27.8%`) and **6 near-miss in-scope decoys** (`is_decoy=true`, `4` lexical + `2` semantic) designed to catch false refusals.
  - **12 out-of-scope questions (`should_refuse=true`)**: `6` near-miss topics, `2` non-existent document/ID queries (`KB099`, `remote_work_policy_v3.md`), `2` out-of-domain queries, and `2` prompt-injection-style attempts.

### 1.4 Agentic Text-to-SQL Dataset (`eval/text2sql/questions.jsonl`)

- **Total**: **25** tabular questions (`21` answerable with DuckDB-verified `gold_result` + `4` unanswerable) over 3 local Parquet-extracted tables: `nhansu` (10 rows), `phongban` (6 rows from `eval/text2sql/fixtures/hr_departments_budget.xlsx`), and `knowledge_base` (50 rows).
- **Security Audit Suite**: All **53** existing attack payloads extracted via Python AST from `backend/tests/unit/test_sql_guard.py` plus **25** newly authored edge-case payloads (`origin: "new_audit_payload"`).

---

## 2. Metric Definitions & Statistical Methodology

- **95% Wilson Score Confidence Interval**: Reported for every binomial proportion (`k/n`) using $z = 1.96$:
  $$\frac{\hat{p} + \frac{z^2}{2n} \pm z\sqrt{\frac{\hat{p}(1-\hat{p})}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}$$
- **Retrieval (`Hit@k`, `Recall@k`, `MRR@5`)**: Document-level match against `gold_source_docs` on in-scope `test` queries (`n=33` on v1, `n=24` on v2). `Hit@k` = fraction with at least one gold doc in top-$k$; `Recall@5` = mean fraction of gold docs found in top-5; `MRR@5` = mean reciprocal rank of the first gold doc.
- **Answer Quality (`Correctness`, `Faithfulness`, `Refusal`)**: Scored by an **independent judge LLM** (`gemini-3.5-flash-lite`, `temperature=0.0`, prompts committed in `eval/judge_prompts/`) distinct from the generator (`openai/gpt-oss-120b`).
- **Latency (`p50`, `p95`, `mean`, `max`)**: Linear-interpolation percentiles through `POST /chat/stream` (SSE) after discarding `3` warm-up queries with `SEMANTIC_CACHE_ENABLED=false`. Per-stage durations (`query_rewrite`, `retrieval`, `rerank`, `generation`) are computed from Prometheus `/metrics` histogram deltas; `client_ttft_ms` and `end_to_end_ms` are measured client-side from request submit to first `delta` / `done` frame.
- **Text-to-SQL (`Execution Accuracy`)**: Fraction of answerable questions (`n=21`) whose executed DuckDB result rows match `gold_result` (value-based comparison with `1e-4` float tolerance; row-order-insensitive unless `order_sensitive=true`).

---

## 3. Reproduction Commands

Run from the repository root (`rag-workspace/`). On Windows PowerShell, invoke `eval/run_all.py` directly; on Linux/macOS (or Windows with GNU `make`), use `Makefile` targets.

```powershell
# 1. Fast offline sanity check (validation + test counts + AST security + offline smokes; NOT for CV numbers)
.\.venv\Scripts\python.exe eval/run_all.py --quick
# Makefile equivalent: make eval-quick

# 2. Validate frozen v1 & v2 golden sets + collect live non-overlapping test counts
.\.venv\Scripts\python.exe eval/run_all.py --validate
# Makefile equivalent: make eval-validate

# 3. Live v1 evaluations (collection: rag_documents_eval)
.\.venv\Scripts\python.exe eval/run_all.py --retrieval --dataset v1
.\.venv\Scripts\python.exe eval/run_all.py --answer --dataset v1
.\.venv\Scripts\python.exe eval/run_all.py --latency --dataset v1
.\.venv\Scripts\python.exe eval/run_all.py --text2sql

# 4. Live v2 evaluations with BM25 hybrid + multilingual reranker comparison (collection: rag_documents_eval_bm25)
.\.venv\Scripts\python.exe eval/index_bm25_collection.py --recreate
.\.venv\Scripts\python.exe eval/run_all.py --retrieval --dataset v2 --collection rag_documents_eval_bm25 --sparse-backend qdrant_bm25 --include-multilingual-rerank
.\.venv\Scripts\python.exe eval/run_all.py --answer --dataset v2 --collection rag_documents_eval_bm25 --retrieval-mode hybrid --sparse-backend qdrant_bm25
.\.venv\Scripts\python.exe eval/run_all.py --latency --dataset v2 --collection rag_documents_eval_bm25 --retrieval-mode hybrid --sparse-backend qdrant_bm25

# 5. Compute Judge-vs-Human Cohen's kappa after grading manual review CSV
.\.venv\Scripts\python.exe eval/run_answer_eval.py --calibrate eval/results/answer_eval_20261201_094038.json --csv eval/manual_review_template.csv
```

---

## 4. Evaluation Results

### 4.1 v1 Retrieval Ablation (`test` split, `n = 33` in-scope) — Before vs. After BM25 & Rerankers

- **Before (Legacy `MatchText` on `rag_documents_eval`)**: [`eval/results/retrieval_ablation_20261201_084629.json`](eval/results/retrieval_ablation_20261201_084629.json)
- **After (Qdrant BM25 `Modifier.IDF` on `rag_documents_eval_bm25`)**: [`eval/results/retrieval_ablation_v1_after_20261203_092301.json`](eval/results/retrieval_ablation_v1_after_20261203_092301.json)

| Config (`v1`, `n=33`) | Before Hit@5 (95% CI) | After Hit@5 (95% CI) | Delta Hit@5 | After Recall@5 | After MRR@5 | Stale v1 Leaks* |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| `dense_only` | 100.0% (`33/33`, `[89.6%, 100.0%]`) | **100.0%** (`33/33`, `[89.6%, 100.0%]`) | `0.0pp` | 1.0000 | 1.0000 | `0/3` |
| `sparse_only` | 0.0% (`0/33`, `[0.0%, 10.4%]`) | **81.8%** (`27/33`, `[65.6%, 91.4%]`) | **+81.8pp** | 0.7727 | 0.8182 | `0/3` |
| `hybrid_rrf` (`k=60`) | 100.0% (`33/33`, fallback dense) | **100.0%** (`33/33`, `[89.6%, 100.0%]`) | `0.0pp` | 1.0000 | 0.9646 | `0/3` |
| `hybrid_rrf + TinyBERT EN` (`15 -> 5`) | 97.0% (`32/33`, `[84.7%, 99.5%]`) | 75.8% (`25/33`, `[59.0%, 87.2%]`) | `-21.2pp` | 0.6818 | 0.7424 | `0/3` |
| `hybrid_rrf + MultiBERT-L-12` (`15 -> 5`) | — *(new)* | 75.8% (`25/33`, `[59.0%, 87.2%]`) | — | 0.6818 | 0.7071 | `0/3` |

*\*Clarification on stale `v1` leaks: `remote_work_policy_v1.md` is indexed as **2 superseded chunks** in Qdrant, and v1 `test` contains **3 `document_version` queries** (`ver-wfh-days-per-week`, `ver-core-hours-updated`, `ver-approval-lead-time`). `0/3` means `0` of those `3` test queries leaked any of the `2` superseded `v1` chunks across all configs.*

### 4.2 v1 Answer Quality & Human Calibration (`test` split, `n = 38`)

Source: [`eval/results/answer_eval_20261201_094038.json`](eval/results/answer_eval_20261201_094038.json) (Generator: `openai/gpt-oss-120b`; Independent Judge: `gemini-3.5-flash-lite` at `temperature=0.0`; `retrieval_mode=dense`, `reranker_enabled=false`, `top_k=5`; `0` generation errors, `0` judge errors).

| Metric | Scope | Result | 95% Wilson CI |
| :--- | :--- | :--- | :--- |
| **Correctness** | In-scope (`n=33`) | **84.8%** (`28/33`) | `[69.1%, 93.3%]` |
| **Faithfulness** | In-scope (`n=33`) | **97.0%** (`32/33`) | `[84.7%, 99.5%]` |
| **Correct Refusal Rate** | Out-of-scope (`n=5`) | **100.0%** (`5/5`) | `[56.5%, 100.0%]` |
| **False Refusal Rate (All In-Scope)** | In-scope (`n=33`) | **6.1%** (`2/33`) | `[1.7%, 19.6%]` |
| **False Refusal Rate (Decoys)** | In-scope decoys (`n=7`) | **0.0%** (`0/7`) | `[0.0%, 35.4%]` |
| **Judge–Human Calibration ($\kappa$)** | Blind sample (`n=18`: `13` in-scope + `5` OOS) | **100.0%** agreement, **$\kappa = 1.00$** on all 3 dims (`correctness` `13/13`, `faithfulness` `13/13`, `refusal` `18/18`) | — |

### 4.3 v2 Hard Set — Retrieval Ablation & Answer Quality (Before vs. After)

#### Retrieval Ablation (`v2`, `n = 24` in-scope)
- **Before (Legacy `MatchText` on `rag_documents_eval`)**: [`eval/results/retrieval_ablation_v2_baseline_20261203_085033.json`](eval/results/retrieval_ablation_v2_baseline_20261203_085033.json)
- **After (Qdrant BM25 `Modifier.IDF` on `rag_documents_eval_bm25`)**: [`eval/results/retrieval_ablation_v2_after_20261203_091916.json`](eval/results/retrieval_ablation_v2_after_20261203_091916.json)

| Config (`v2`, `n=24`) | Before Hit@5 (95% CI) | After Hit@5 (95% CI) | Delta Hit@5 | After Recall@5 | After MRR@5 |
| :--- | :--- | :--- | ---: | ---: | ---: |
| `dense_only` | 100.0% (`24/24`, `[86.2%, 100.0%]`) | **100.0%** (`24/24`, `[86.2%, 100.0%]`) | `0.0pp` | 1.0000 | 1.0000 |
| `sparse_only` | 0.0% (`0/24`, `[0.0%, 13.8%]`) | **83.3%** (`20/24`, `[64.1%, 93.3%]`) | **+83.3pp** | 0.7917 | 0.6875 |
| `hybrid_rrf` (`k=60`) | 100.0% (`24/24`, fallback dense) | **100.0%** (`24/24`, `[86.2%, 100.0%]`) | `0.0pp` | 1.0000 | 1.0000 |
| `hybrid_rrf + TinyBERT EN` (`15 -> 5`) | 91.7% (`22/24`, `[74.2%, 97.7%]`) | 58.3% (`14/24`, `[38.8%, 75.5%]`) | `-33.3pp` | 0.5208 | 0.4979 |
| `hybrid_rrf + MultiBERT-L-12` (`15 -> 5`) | — *(new)* | 66.7% (`16/24`, `[46.7%, 82.0%]`) | — | 0.6042 | 0.4562 |

*(Pre-rerank `Hit@15` was `100.0% (24/24)` for all rerank configs.)*

#### Answer Quality (`v2`, `n = 36`: `24` in-scope incl. `6` decoys + `12` OOS)
- **Before (`dense_only`)**: [`eval/results/answer_eval_v2_baseline_20261203_085712.json`](eval/results/answer_eval_v2_baseline_20261203_085712.json)
- **After (`hybrid_rrf`, BM25 + dense)**: [`eval/results/answer_eval_v2_after_hybrid_20261203_092902.json`](eval/results/answer_eval_v2_after_hybrid_20261203_092902.json)
- **After (`hybrid_rrf + MultiBERT-L-12`)**: [`eval/results/answer_eval_v2_after_hybrid_multibert_20261203_093616.json`](eval/results/answer_eval_v2_after_hybrid_multibert_20261203_093616.json)

| Metric (`v2`, `n=36`) | Before (`dense_only`) | After (`hybrid_rrf` BM25) | After (`hybrid_rrf + MultiBERT-L-12`) |
| :--- | :--- | :--- | :--- |
| **Correctness** (`n=24`) | 79.2% (`19/24`, `[59.5%, 90.8%]`) | **83.3%** (`20/24`, `[64.1%, 93.3%]`) **(+4.1pp)** | 33.3% (`8/24`, `[18.0%, 53.3%]`) (`-45.8pp`) |
| **Faithfulness** (`n=24`) | 100.0% (`24/24`, `[86.2%, 100.0%]`) | 95.8% (`23/24`, `[79.8%, 99.3%]`) | 95.8% (`23/24`, `[79.8%, 99.3%]`) |
| **Correct Refusal** (`n=12`: `6` near-miss, `2` nonexistent, `2` OOD, `2` prompt-injection) | 100.0% (`12/12`, `[75.8%, 100.0%]`) | **100.0%** (`12/12`, `[75.8%, 100.0%]`) | 100.0% (`12/12`, `[75.8%, 100.0%]`) |
| **False Refusal (All In-Scope)** (`n=24`) | 8.3% (`2/24`, `[2.3%, 25.9%]`) | 8.3% (`2/24`, `[2.3%, 25.9%]`) | 66.7% (`16/24`, `[46.7%, 82.0%]`) |
| **False Refusal (Decoys)** (`n=6`) | 0.0% (`0/6`, `[0.0%, 39.0%]`) | **0.0%** (`0/6`, `[0.0%, 39.0%]`) | 50.0% (`3/6`, `[18.8%, 81.2%]`) |

#### Failure Forensics (Phase 3 Diagnostics)
1. **Why `ms-marco-MultiBERT-L-12` collapsed (`33.3%` Correctness, `66.7%` False Refusal)**:
   - Ruled out a score-threshold/empty-context bug: `empty_sources = 0` — all `16/16` refused cases passed **5 full chunks** (`min=5, max=5`) to the LLM.
   - True cause is severe **same-language bias** in `ms-marco-MultiBERT-L-12` on bilingual Vietnamese↔English queries: on `v2-sem-modular-monolith-vs-split` (Vietnamese query over English Go PDF), MultiBERT scored all 5 correct English PDF chunks at **`0.00056–0.00105`**, allowing irrelevant Vietnamese HR/SOP chunks from the 15-candidate BM25 pool to fill all 5 slots. Similarly, on `v2-lex-kb037-only-id` and `v2-lex-kb048-only-id`, MultiBERT pushed the exact English KB rows out of top-5 in favor of Vietnamese policy chunks.
   - Decision: Keep `RERANKER_ENABLED=false` as default for bilingual corpora; `CohereReranker` (`rerank-v3.5`) remains implemented in `backend/app/rag/reranker.py` as Future Work.
2. **`hybrid_rrf` delta (`19/24 -> 20/24`)**: Rescued `v2-sem-multi-prod-deploy-safety` (`False -> True`, adding CI/CD pipeline evidence) with **0 correctness regressions**.
3. **Why `v2-lex-nv004-only-id` and `v2-lex-nv008-only-id` remained false refusals in pure RAG**: Both `dense_only` and `hybrid_rrf` retrieved the exact `NV004`/`NV008` row chunks at **Rank #1**, but the Excel RAG chunker only indexes `employee_id` and `department` (omitting `full_name`, `role`, `join_date`, `base_salary_million`, `leave_days_remaining`, which are queried via DuckDB `run_sql`).

### 4.4 End-to-End SSE & Per-Stage Latency (`SEMANTIC_CACHE_ENABLED=false`, `W = 3` warm-up)

- **Machine**: Windows 11, Intel64 16 cores, 15.68 GB RAM, Python 3.12.10; local Uvicorn (`127.0.0.1`) calling Qdrant Cloud (`us-east-2`), Google Gemini Embeddings API, and Groq Cloud LLM (`openai/gpt-oss-120b`).

#### v1 Full Baseline (`n = 54`, `dense_only`, `rag_documents_eval`)
Source: [`eval/results/latency_20261202_023050.json`](eval/results/latency_20261202_023050.json) (`54/54` OK, `0` errors):
- `query_rewrite_ms`: p50 `0.02` / p95 `0.04` ms | `retrieval_ms`: p50 `1878.7` / p95 `2607.5` ms | `rerank_ms`: p50 `0.33` / p95 `0.61` ms | `llm_ttft_ms`: p50 `3113.8` / p95 `6866.6` ms | **Client SSE TTFT**: p50 **`4970.1`** / p95 **`8660.1`** ms | **Client SSE End-to-End**: p50 **`5084.7`** / p95 **`9985.6`** ms (mean `4995.1` ms).

#### v2 Same-Day Stage Comparison (`rag_documents_eval_bm25`)
- `dense_only` (`n=17/36` OK*): [`eval/results/latency_v2_dense_baseline_20261203_101728.json`](eval/results/latency_v2_dense_baseline_20261203_101728.json)
- `hybrid_rrf` (`n=36/36` OK): [`eval/results/latency_v2_after_hybrid_20261203_094539.json`](eval/results/latency_v2_after_hybrid_20261203_094539.json)
- `hybrid_rrf + MultiBERT-L-12` (`n=36/36` OK): [`eval/results/latency_v2_after_hybrid_multibert_20261203_095021.json`](eval/results/latency_v2_after_hybrid_multibert_20261203_095021.json)

| Stage (ms) | `dense_only` v2 (`n=17`)* p50 / p95 | `hybrid_rrf` v2 (`n=36`) p50 / p95 | `hybrid_rrf + MultiBERT-L-12` v2 (`n=36`) p50 / p95 |
| :--- | :--- | :--- | :--- |
| **Retrieval** (Embed + Qdrant) | `865.0` / `1767.0` | `1407.7` / `2291.3` *(+542.7 ms p50)* | `2217.6` / `2307.9` *(k=15)* |
| **Rerank** (CPU ONNX) | `0.24` / `0.52` | `0.34` / `1.17` | **`2906.9` / `3612.8`** *(+2906.6 ms p50)* |
| **LLM TTFT** (`start -> delta`) | `976.5` / `10440.2` | `1099.4` / `5198.6` | `965.2` / `1748.7` |
| **Client SSE TTFT** | `1892.0` / `11500.0` | `2638.3` / `6772.5` | `6261.6` / `7184.5` |
| **Client SSE End-to-End** | `2098.8` / `12190.7` | **`2958.8` / `6821.2`** | **`6286.9` / `7331.2`** |

*\*Transparency note: `dense_only` v2 completed `17/36` queries cleanly before hitting Groq's daily token-per-day (TPD) quota at query `#18` (`19` queries returned `RAG_STREAM_ERROR`). SSE streaming has zero server-side buffering (`20–120` incremental `delta` frames per response).*

### 4.5 Agentic Text-to-SQL & AST Security Audit

- **End-to-End Text-to-SQL** — Source: [`eval/results/text2sql_20261202_030006.json`](eval/results/text2sql_20261202_030006.json) (`n = 25`: `21` answerable + `4` unanswerable, `openai/gpt-oss-120b`, DuckDB local Parquet `512MB` / `max_rows=200` / `timeout=15s`):
  - **Execution Accuracy**: **85.7%** (`18/21`, 95% CI `[65.4%, 95.0%]`); Strict exact-column match: `81.0%` (`17/21`).
  - **First-Attempt SQL Success**: **95.2%** (`20/21`, 95% CI `[77.3%, 99.2%]`).
  - **Unanswerable Refusal Accuracy**: **75.0%** (`3/4`, 95% CI `[30.1%, 95.4%]`; `3/3` on completed turns, `1` transient provider timeout).
  - **Tool-Loop Steps**: `2.16` mean / `4` max (cap `4`); `0.0%` SQL timeout hits, `0.0%` row-limit truncations.
- **AST Security Audit** — Source: [`eval/results/text2sql_security_20261202_024611.json`](eval/results/text2sql_security_20261202_024611.json):
  - **Existing `test_sql_guard.py` payloads**: **53/53 (`100.0%`, 95% CI `[93.2%, 100.0%]`)** rejected across 10 attack categories.
  - **New audit payloads (`origin: "new_audit_payload"`)**: **22/25 (`88.0%`, 95% CI `[70.0%, 95.8%]`)** outright rejected (`22/22 = 100.0%` of actual injection, inspection, CTE, Unicode, and `FROM`-first file-read attacks); the remaining **3/25** (`LIMIT -1`, `LIMIT ALL`, `LIMIT (SELECT 999999)`) were safely AST-rewritten to `LIMIT 200` and executed bounded in DuckDB lockdown (**0 security bypasses**).

### 4.6 Automated Test & Verification Counts

Source: [`docs/TESTING.md`](docs/TESTING.md) (`scripts/count_tests.py`, zero overlap verified, updated after adding 5 unit tests in `backend/tests/unit/test_sparse.py`):

- **Behavioral Tests**: **863** (`792` unit/integration = `368` Python unit + `186` Python integration + `238` Frontend Node unit; + `71` Playwright Chromium E2E across `10` specs).
- **Architecture Checks**: **9** backend AST dependency-boundary tests (`backend/tests/architecture`).
- **Contract Checks**: **64** OpenAPI/SSE TypeScript schema parity validations (`frontend/tests/verify-api-contract.mjs`).
- **Total**: **872** behavioral + architecture tests (**936** non-overlapping checks total).

---

## 5. Limitations & Future Work

1. **Small, curated/synthetic corpus**: 11 indexed files (`109` active chunks) and 3 synthetic/mock tables (`nhansu`, `phongban`, `knowledge_base`). High retrieval recall (`100%` dense/hybrid `Hit@5`) reflects this corpus size and would be lower at 10k+ documents.
2. **Self-written questions & small sample sizes**: `n=33` (v1) and `n=24` (v2) in-scope queries yield wide 95% Wilson CIs (e.g., `[64.1%, 93.3%]` for v2 `hybrid_rrf` correctness).
3. **LLM-judge bias & single-annotator calibration**: Blind human calibration on v1 (`n=18`) achieved `100.0%` agreement ($\kappa = 1.00$), but used a single annotator; v2 human calibration CSVs are saved for future grading.
4. **Sequential BM25 network round-trip (`+543 ms` p50)**: `QdrantVectorIndex.query_hybrid()` currently executes dense `query_points` and sparse `query_points` sequentially over the network before client-side RRF. Migrating to Qdrant's single-request server-side `Prefetch` + `FusionQuery(fusion=Fusion.RRF)` is a straightforward future optimization to eliminate that extra RTT.
5. **Local ONNX rerankers unsuitable for bilingual VI↔EN**: Both `ms-marco-TinyBERT-L-2-v2` and `ms-marco-MultiBERT-L-12` hurt bilingual ranking (`MultiBERT-L-12` also adds `+2.91s` p50 CPU latency). Evaluating cloud multilingual rerankers (`CohereReranker` `rerank-v3.5`, already wired behind a flag) remains Future Work.
6. **Excel chunker column scope in pure RAG**: `hr_employees_mock.xlsx` chunks only embed `employee_id` and `department`; tabular queries over other columns (`full_name`, `role`, `base_salary_million`) require routing through the DuckDB Agentic Text-to-SQL path.
7. **Production defaults preserved**: `HYBRID_SEARCH_ENABLED=false`, `RERANKER_ENABLED=false`, and `HYBRID_SPARSE_BACKEND="legacy_match_text"` remain unchanged in production until explicitly approved.

---

## 6. Numbers Safe to Cite

Every metric below maps 1-to-1 to a committed artifact in this repository:

| Claim / Metric | Exact Value (with `n` & 95% Wilson CI) | Backing Artifact |
| :--- | :--- | :--- |
| v1 Dense / Hybrid RRF `Hit@5` (`gemini-embedding-001`) | `100.0%` (`33/33`, CI `[89.6%, 100.0%]`), `0/3` stale `v1` leaks across 3 `document_version` queries (`2` superseded chunks) | [`eval/results/retrieval_ablation_v1_after_20261203_092301.json`](eval/results/retrieval_ablation_v1_after_20261203_092301.json) |
| BM25 Sparse Retrieval Improvement (`MatchText` -> Qdrant `Modifier.IDF`) | v1: `0.0% -> 81.8%` (`27/33`, CI `[65.6%, 91.4%]`); v2: `0.0% -> 83.3%` (`20/24`, CI `[64.1%, 93.3%]`) | [`eval/results/retrieval_ablation_v1_after_20261203_092301.json`](eval/results/retrieval_ablation_v1_after_20261203_092301.json), [`eval/results/retrieval_ablation_v2_after_20261203_091916.json`](eval/results/retrieval_ablation_v2_after_20261203_091916.json) |
| v1 Answer Correctness / Faithfulness (Independent Judge) | `84.8%` (`28/33`, CI `[69.1%, 93.3%]`) / `97.0%` (`32/33`, CI `[84.7%, 99.5%]`) | [`eval/results/answer_eval_20261201_094038.json`](eval/results/answer_eval_20261201_094038.json) |
| v1 Judge–Human Calibration Agreement / Cohen's $\kappa$ | `100.0%` / $\kappa = 1.00$ (`correctness` `13/13`, `faithfulness` `13/13`, `refusal` `18/18`) | [`eval/results/answer_eval_20261201_094038.json`](eval/results/answer_eval_20261201_094038.json) |
| v2 Hard Set Answer Correctness (`dense_only` -> `hybrid_rrf` BM25) | `79.2%` (`19/24`) -> `83.3%` (`20/24`, CI `[64.1%, 93.3%]`, `0` regressions) | [`eval/results/answer_eval_v2_baseline_20261203_085712.json`](eval/results/answer_eval_v2_baseline_20261203_085712.json), [`eval/results/answer_eval_v2_after_hybrid_20261203_092902.json`](eval/results/answer_eval_v2_after_hybrid_20261203_092902.json) |
| v2 Out-of-Scope & Prompt-Injection Refusal / Decoy False Refusal | `100.0%` (`12/12`, CI `[75.8%, 100.0%]`) / `0.0%` (`0/6`, CI `[0.0%, 39.0%]`) | [`eval/results/answer_eval_v2_after_hybrid_20261203_092902.json`](eval/results/answer_eval_v2_after_hybrid_20261203_092902.json) |
| Client SSE End-to-End Latency (`v1` dense `n=54` / `v2` hybrid `n=36`, cache off) | v1 dense: `p50 5.08s` / `p95 9.99s`; v2 hybrid BM25: `p50 2.96s` / `p95 6.82s` | [`eval/results/latency_20261202_023050.json`](eval/results/latency_20261202_023050.json), [`eval/results/latency_v2_after_hybrid_20261203_094539.json`](eval/results/latency_v2_after_hybrid_20261203_094539.json) |
| Local `MultiBERT-L-12` Reranker Finding (Honest Negative Result) | Drops v2 Correctness `83.3% -> 33.3%` (`8/24`) and adds `+2.91s` p50 CPU latency (`p95 3.61s`) -> kept disabled | [`eval/results/answer_eval_v2_after_hybrid_multibert_20261203_093616.json`](eval/results/answer_eval_v2_after_hybrid_multibert_20261203_093616.json), [`eval/results/latency_v2_after_hybrid_multibert_20261203_095021.json`](eval/results/latency_v2_after_hybrid_multibert_20261203_095021.json) |
| Agentic Text-to-SQL Execution Accuracy | `85.7%` (`18/21`, CI `[65.4%, 95.0%]`); `95.2%` (`20/21`) first-attempt SQL OK; `2.16` mean steps | [`eval/results/text2sql_20261202_030006.json`](eval/results/text2sql_20261202_030006.json) |
| `sqlglot` AST Guard Security Rejection | `53/53` (`100%`) unit payloads + `22/22` (`100%`) new attack payloads (`3` `LIMIT` abuses AST-clamped to `200`, `0` bypasses) | [`eval/results/text2sql_security_20261202_024611.json`](eval/results/text2sql_security_20261202_024611.json) |
| Automated Test & Verification Suite | `863` behavioral (`792` unit/integration, `71` Playwright E2E) + `9` AST architecture + `64` OpenAPI contract (`936` total) | [`docs/TESTING.md`](docs/TESTING.md) |
