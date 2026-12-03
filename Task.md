# Evaluation Hardening Plan — `rag-workspace`

Detailed, executable plan to harden the evaluation of `rag-workspace` so all reported metrics are reproducible, statistically grounded, and defensible in technical interviews.

---

## 1. Repo facts

Verified directly from the repository (no guesses):

1. **Chat endpoints & calling interface**:
   - Mounted at app root in `backend/app/main.py` (no `/api` prefix).
   - `POST /chat` (`backend/app/api/routes/chat.py`): request schema `ChatRequest` (`question`, optional `attachments` up to 20, optional `session_id`, optional `ui_context`) in `backend/app/api/schemas/chat_documents.py`; returns `ChatResponse` (`request_id`, `session_id`, `user_message_id`, `assistant_message_id`, `answer`, `sources`, `citations`, `metadata`, `usage`, `status`, `error`).
   - `POST /chat/stream` (`backend/app/api/routes/chat.py`): accepts `ChatRequest`; returns `StreamingResponse` (`text/event-stream`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`) emitting typed SSE frames defined in `backend/app/api/streaming/sse_schema.py`: `start`, `metadata`, `citation` (schema present; deferred at runtime), `status` (schema present; deferred on transport), `delta`, `done`, `error`.
   - Script invocation: either HTTP against `uvicorn app.main:app --app-dir backend --port 8000` (using `httpx` / `requests` for JSON and SSE) or in-process via `prepare_rag_request` / `prepare_rag_request_from_components` / `answer_question_async` / `astream_rag_answer` (`backend/app/chat/pipeline.py`) and `ChatOrchestrator` (`backend/app/chat/orchestrator.py`).
2. **Retrieval pipeline & toggleability**:
   - **Dense search**: `QdrantVectorIndex.query()` (`backend/app/infrastructure/qdrant_vector_index.py`), invoked by `QdrantActiveVersionRetriever._get_relevant_documents()` (`backend/app/rag/retriever.py`) when `settings.hybrid_search_enabled` is `False`.
   - **Sparse/Keyword search & RRF fusion**: `QdrantVectorIndex.query_hybrid()` combines dense `self.query()` with Qdrant payload full-text `scroll()` (`MatchText` on `chunk_text`, `TokenizerType.WORD`, `lowercase=True`) via Reciprocal Rank Fusion (`1.0 / (rrf_k + rank)`, `HYBRID_RRF_K = 60`).
     - *Gap for sparse-only*: `QdrantVectorIndex.query_hybrid(query_text=..., query_vector=None)` already supports skipping dense search, **but** `QdrantActiveVersionRetriever` (`backend/app/rag/retriever.py`) unconditionally embeds the query and only switches on `settings.hybrid_search_enabled: bool`. **Minimal change required**: add an optional `retrieval_mode: Literal["auto", "dense", "sparse", "hybrid"] = "auto"` argument to `QdrantActiveVersionRetriever` and `get_retriever()` (default `"auto"` preserves existing `settings.hybrid_search_enabled` behavior).
   - **Reranking**: `backend/app/rag/reranker.py` (`FlashRankReranker` default `ms-marco-TinyBERT-L-2-v2`, `CohereReranker` `rerank-v3.5`, `PassThroughReranker`). Toggleable via `RERANKER_ENABLED` (`backend/app/shared/config.py`) or `reranker=` injection into `prepare_rag_request_from_components()`. `get_retriever()` fetches `reranker_candidate_top_k=15` when enabled else `top_k=5`, then reranks to `top_k=5`.
   - **Query rewriting**: `QueryRewriter` (`backend/app/chat/query_rewriting.py`), always constructed via `create_query_rewriter(settings)` inside `prepare_rag_request_from_components()` (`backend/app/chat/pipeline.py`). Currently **has no `Settings` boolean toggle** (only skipped when `history_turns` is empty or `QueryDependencyDetector` finds no context reference, or bypassed by passing a pass-through `query_rewriter=` into `prepare_rag_request_from_components()`). **Minimal change required**: add `query_rewrite_enabled: bool = True` to `Settings` or pass a pass-through `query_rewriter` in ablation scripts.
   - **Multi-query & Corrective RAG**: `MULTI_QUERY_ENABLED=false` (`backend/app/chat/multi_query.py`), `CORRECTIVE_RAG_ENABLED=false` (`backend/app/chat/corrective.py`), both toggleable via `Settings`.
3. **Existing golden sets & scoring**:
   - `backend/evaluation/datasets/golden_set.json`: **9 questions** (7 in-doc over `qdrant.md`, `chunking.md`, `llm-embedding.md`; 2 out-of-doc: `"Thủ đô của Nhật Bản là gì?"`, `"Giá vàng thế giới hôm nay là bao nhiêu?"`), fields `{id, question, expected_sources, expected_facts, expect_fallback}`.
   - Scored by `backend/evaluation/runner/eval_cli.py` + `backend/evaluation/scoring/metrics.py` (`retrieval_hit`, `retrieval_recall` by file name, `answer_fact_coverage`, `faithfulness_ratio >= 0.7`, `fallback_correct`) and `backend/evaluation/runner/baseline_eval.py` + `ragas_metrics.py` (offline deterministic heuristic).
   - Additional existing datasets: `golden_set_v2.json` (**14** questions), `history_golden_set.json` (**5** multi-turn cases), `agent_sql_golden_set.json` (**9** agent/SQL cases).
   - Committed results in `backend/evaluation/results/`: `m05_qdrant_eval.json` (9 cases, live Qdrant `rag_documents_eval`, ran with `nvidia/nemotron-3-super-120b-a12b:free` on `2026-10-12`), `p5_history_eval.json` (5 multi-turn cases, live `openai/gpt-oss-120b`), `phase1_baseline.{json,md}` (offline heuristic).
4. **LLM(s), embedding model, env vars & Judge availability**:
   - Generator LLM: `LLM_MODEL = "openai/gpt-oss-120b"` via Groq OpenAI-compatible API (`OPENAI_BASE_URL=https://api.groq.com/openai/v1`, `GROQ_API_KEY`).
   - Corrective grader LLM: `CORRECTIVE_GRADER_MODEL = "llama-3.1-8b-instant"` (same `GROQ_API_KEY`).
   - Embeddings: `EMBEDDING_PROVIDER = "google"`, `EMBEDDING_MODEL = "gemini-embedding-001"` (`EMBEDDING_API_KEY`, 3072-dim).
   - Optional reranker key: `COHERE_API_KEY` (commented in `.env.example`; FlashRank runs locally via ONNX).
   - Judge model: `CustomLlmJudge` exists in `backend/evaluation/scoring/llm_judge.py` (accepts any LangChain `llm` or `invoke_fn`), **but** `.env.example` and `backend/app/shared/config.py` define no dedicated `JUDGE_LLM_MODEL` or `JUDGE_API_KEY`. A different model (e.g., `llama-3.3-70b-versatile` on Groq or a Gemini/OpenAI model) must be selected by the owner.
5. **Text-to-SQL module**:
   - Tool loop: `ChatOrchestrator` (`backend/app/chat/orchestrator.py`) + `AgenticRunner` (`backend/app/chat/agent.py`, `MAX_AGENT_STEPS = 4`, `CHAT_TURN_TIMEOUT_SECONDS = 120.0`), binding `count_documents`, `list_documents`, `rag_search`, `run_sql` (`backend/app/chat/agent_tools.py`, `backend/app/documents/excel/sql_service.py`). Treats `TOOL_INVALID_ARGUMENTS` and `TOOL_TIMEOUT` on `run_sql` as recoverable so the LLM receives the error + valid column hints via `ToolMessage` to self-correct.
   - Validation: `validate_and_rewrite_sql()` in `backend/app/documents/excel/sql_guard.py` (`sqlglot` DuckDB dialect): enforces single `SELECT`/`UNION`/`INTERSECT`/`EXCEPT`/CTE statement, table whitelist, blocks DDL/DML/PRAGMA/SET/COPY/ATTACH/INSTALL/LOAD/CALL/EXPORT/`SELECT INTO` and file/system functions (`read_*`, `glob`, `getenv`, `duckdb_*`, `httpfs_*`, `s3_*`), AST-enforces `LIMIT <= 200` (`DUCKDB_MAX_ROWS`).
   - Execution limits: `DuckDBSqlExecutor` (`backend/app/infrastructure/duckdb_executor.py`) enforces `DUCKDB_MEMORY_LIMIT = "512MB"`, `DUCKDB_THREADS = 2`, `DUCKDB_QUERY_TIMEOUT_SECONDS = 15.0` (watchdog `conn.interrupt()`), `disabled_filesystems = 'LocalFileSystem'`, `lock_configuration = true`.
   - 53 attack payloads: `backend/tests/unit/test_sql_guard.py` (10 security rejection methods totaling **53** `assert_rejected(...)` payloads + 1 AST rewrite method with 5 assertions), plus real-DuckDB lockdown tests in `backend/tests/unit/test_duckdb_executor.py`.
   - Excel fixtures: `data/hr_employees_mock.xlsx` (sheet `NhanSu`, 10 data rows, 10 columns) and `data/prompt/enterprise_it_knowledge_base.xlsx` (sheet `Knowledge Base`, 50 data rows, 5 columns + `README` sheet). Parquet conversion happens in `backend/app/documents/excel/tabular.py`.
6. **Test layout & verified counts (collected read-only)**:
   - Backend `unittest.TestLoader().discover`: `backend/tests/architecture` = **9**; `backend/tests/unit` = **361**; `backend/tests/integration` = **186** (across 20 files). (`backend/tests/smoke` holds 20 separate smoke scripts, excluded from discovery.)
   - Frontend `node --test tests/*.test.mjs`: **238** tests across 10 files.
   - Frontend `npx.cmd playwright test --list`: **71** E2E scenarios across 10 `frontend/e2e/*.spec.mts` files.
   - Frontend `node tests/verify-api-contract.mjs`: **64** REST/SSE/health OpenAPI schema parity checks (standalone script; **0 overlap** with the 238 Node tests).
   - Count decomposition: `785 = 361 + 186 + 238` (behavioral unit/integration), `71` (behavioral E2E), `9` (AST architecture checks), `64` (OpenAPI contract checks).
7. **Corpus**:
   - `backend/evaluation/datasets/corpus/`: 5 Vietnamese synthetic/architecture text files (`chunking.md` 417B, `llm-embedding.md` 384B, `qdrant.md` 446B, `hr-leave-policy.md` 2029B, `security-incident-sop.txt` 1678B).
   - `data/`: `data/hr_employees_mock.xlsx` (10 rows), `data/prompt/enterprise_it_knowledge_base.xlsx` (50 rows, also in `data/documents/`), `data/documents/research_paper_1_ai_rag.pdf` (31,988B), `data/documents/research_paper_2_go_microservices.pdf` (31,888B), `data/documents/test*.txt` (5 tiny placeholder files).
   - Limitations in current indexing: `backend/evaluation/runner/eval_cli.py` only globs `*.md` (skips `security-incident-sop.txt`, PDFs, and `.xlsx`), uses deterministic `uuid5` IDs into `rag_documents_eval`, and does not test multi-version superseding (`v1` -> `v2` active-version filtering).

---

## 2. Resolved decisions & Open questions

All initial open questions were resolved by the owner on `2026-12-01`:

1. **Judge LLM**: Approved `gemini-2.5-flash` via Google AI Studio (`JUDGE_BASE_URL`, `JUDGE_LLM_MODEL`, `JUDGE_API_KEY` configured in `.env`). Model is distinct from generator `openai/gpt-oss-120b`.
2. **Directory layout**: Approved root `eval/` layout (`eval/golden_set.jsonl`, `eval/results/`, etc.); keep `backend/evaluation/` intact so existing unit tests stay green.
3. **Corpus expansion**: Approved including `data/documents/research_paper_1_ai_rag.pdf` and `data/documents/research_paper_2_go_microservices.pdf` in the eval corpus (plus the 5 text files in `backend/evaluation/datasets/corpus/`, the 2 `.xlsx` fixtures, and a synthetic `v1`/`v2` version pair under `eval/fixtures/versions/`).
4. **Target infrastructure (Tasks 4 & 5)**: Run Task 4 (SSE latency) and Task 5 (Text-to-SQL) locally against local fixtures / `docker-compose --profile local-infra` (`STORAGE_BACKEND=local`).
5. **Minimal ablation toggles (Task 2)**: Approved adding `retrieval_mode` in `backend/app/rag/retriever.py` and `query_rewrite_enabled` toggle in `backend/app/shared/config.py` / `backend/app/chat/pipeline.py`.
6. **Semantic cache baseline (Task 4)**: Confirmed `SEMANTIC_CACHE_ENABLED=false` for cold-cache latency measurements.

*Remaining open questions*: None. (Task 1 freeze still requires owner review of `needs_human_review: true` rows in `eval/golden_set.jsonl`.)

---

## 3. Evaluation integrity rules

1. **Freeze test split before running**: Write all questions before executing any evaluation. Split `eval/golden_set.jsonl` into `dev` (~30%, usable for pipeline debugging) and `test` (~70%, frozen; report final CV/report numbers **only** on `test`, or explicitly mark full-set metrics where specified like latency). Commit the frozen `test` split to git **before** the first evaluation run. Never tune prompts, chunking, thresholds, or code to pass specific `test` questions.
2. **No cherry-picking or post-hoc edits**: Scores below 100% are expected and valid. Never round up, never drop failing cases, and never modify `key_points` or `gold_source_docs` after observing model outputs.
3. **Artifact-backed numbers only**: Every reported metric must trace to a committed JSON result file under `eval/results/` containing `timestamp_utc`, `git_commit`, `models` (generator, judge, embedding, reranker), `config`, `seed`, and `machine_info` (`os`, `cpu`, `ram_gb`, `python_version`). No number may appear in `EVALUATION.md` or `README.md` without a backing JSON file.
4. **Independent Judge LLM**: The judge model must differ from the generator model (`openai/gpt-oss-120b`). Pin the judge prompt files in `eval/judge_prompts/`, set `temperature=0.0`, and record any failed/unparseable judge calls as `null` (`judge_errors`) rather than falling back to heuristics.
5. **Sample size & 95% Wilson CI**: Report `n` next to every metric and include a 95% Wilson score confidence interval for all binary/proportion metrics when `n` is small (e.g., `n < 100`).
6. **Honest limitations**: Explicitly document corpus size, self-written/synthetic question bias, LLM-judge bias, and network/provider variability in `EVALUATION.md`.
7. **Human review gate**: All assistant-drafted questions must be marked `needs_human_review: true` and reviewed/approved by the owner (`needs_human_review: false`) before freezing the `test` split.
8. **Zero fabrication**: Never invent documents, data, fixtures, or results. Any missing API key, document, or manual label goes into Section 6 (*Owner action items*).

---

## 4. Execution order and dependency graph

```mermaid
flowchart LR
    T1["Task 1: Expand Golden Set (40-60 Qs)\n+ Owner Review & Freeze"] --> T2["Task 2: Retrieval Ablation"]
    T1 --> T3["Task 3: Answer Quality & Calibration"]
    T1 --> T4["Task 4: E2E & Stage Latency"]
    T1 --> T5["Task 5: Text-to-SQL Eval & Security"]
    T6["Task 6: Clean Up Test Counting\n(Independent)"] --> T7["Task 7: Reproducibility Packaging\n& EVALUATION.md"]
    T2 --> T7
    T3 --> T7
    T4 --> T7
    T5 --> T7
```

- **Gate**: Task 1 **must** be reviewed by the owner and committed (`test` split frozen) before Tasks 2, 3, and 4 execute.
- **Parallelizable**: Task 6 (test counting) can run immediately in parallel with Task 1. Once Task 1 is frozen, Tasks 2, 3, 4, and 5 can execute independently in parallel. Task 7 aggregates all committed result JSONs at the end.

---

## 5. Tasks 1–7

### Task 1: Expand golden set to 40–60 questions

- **Goal**: Build a multi-category, bilingual, schema-validated golden dataset (`40–60` questions) with deterministic `dev`/`test` splits and grounded corpus sources, replacing the 9-question smoke set for rigorous evaluation.
- **Why it matters for the CV**: Defends against interviewer criticism that 100% on 9 trivial questions is overfitted; demonstrates stratified evaluation across single-doc, multi-doc, tabular, multilingual/no-diacritic, ambiguous, version-filtered, and refusal/decoy scenarios.
- **Repo-specific context**:
  - Existing sets: `backend/evaluation/datasets/golden_set.json` (9), `golden_set_v2.json` (14), `history_golden_set.json` (5).
  - Existing corpus: `backend/evaluation/datasets/corpus/{chunking.md,llm-embedding.md,qdrant.md,hr-leave-policy.md,security-incident-sop.txt}` and `data/documents/{research_paper_1_ai_rag.pdf,research_paper_2_go_microservices.pdf}`.
  - Note: `backend/app/documents/ingestion.py` & `backend/app/rag/loaders/files.py` support `.pdf`, `.md`, `.markdown`, `.txt`, `.xlsx`.
- **Concrete steps**:
  1. Confirm final eval corpus documents with owner (5 existing text files + 2 PDFs in `data/documents/`, plus any owner-supplied docs, plus versioned `v1`/`v2` variants of at least 1–2 docs for active-version tests).
  2. Retain the existing 9 questions from `backend/evaluation/datasets/golden_set.json` (mapped to the new JSONL schema).
  3. Draft 41–51 new grounded questions to reach ~54 total (`40–60` range) matching target distribution:
     - `single_doc_lookup`: ~15
     - `multi_doc_synthesis`: ~8
     - `table_excel_content`: ~7
     - `multilingual_diacritics` (VN with diacritics / VN without diacritics / EN query over VN doc): ~8
     - `ambiguous_underspecified`: ~4
     - `out_of_scope` (`should_refuse=true`): ~8
     - `document_version` (v1 superseded by v2; active-version filtering): ~4
     - Include 8–10 in-scope "decoy" questions (`is_decoy: true`, unusual wording/edge facts present in docs) across the in-scope categories to measure false refusals.
  4. Mark all drafted questions `needs_human_review: true`. Assign stratified `split`: ~30% `dev`, ~70% `test` (fixed random seed recorded in `eval/README.md`).
  5. Write `eval/validate_golden_set.py` checking: unique `id`, allowed `category`/`split`/`language`, non-empty `key_points` when `should_refuse=false`, every `gold_source_docs` entry exists in the eval corpus (with valid page/section hints where applicable), and split distribution.
  6. Owner reviews, edits if needed, sets `needs_human_review: false`, and commits `eval/golden_set.jsonl` before running Tasks 2–4.
- **Files to create or modify**:
  - Create `eval/golden_set.jsonl`
  - Create `eval/README.md`
  - Create `eval/validate_golden_set.py`
- **Metrics and exact definitions**:
  - Dataset structural stats: `total_count`, `dev_count`, `test_count`, per-category counts, `should_refuse` ratio, `decoy_count`, `unreviewed_count` (must be `0` before freeze).
- **Acceptance criteria**:
  - [ ] `40 <= total_count <= 60`, including all 9 original questions from `backend/evaluation/datasets/golden_set.json`.
  - [ ] Every category matches target counts within ±1; `8 <= decoy_count <= 10`.
  - [ ] `python eval/validate_golden_set.py` exits `0` with `unreviewed_count == 0` and all `gold_source_docs` verified on disk.
  - [ ] `eval/golden_set.jsonl` committed to git prior to first Task 2/3/4 run.
- **Estimated effort**: 4–6 hours (including owner review).
- **Dependencies**: Owner confirmation of corpus documents (Open Question #3).
- **Risks/pitfalls**: Small 5-file text corpus limits genuine multi-doc synthesis questions -> mitigate by including the 2 PDFs in `data/documents/` and/or 2 additional owner documents, and creating explicit `v1`/`v2` versioned test files.
- **Owner action items**: Approve/supply extra eval corpus documents; review all `needs_human_review: true` questions; approve and commit frozen `test` split.

---

### Task 2: Retrieval ablation

- **Goal**: Measure isolated retrieval quality across 4 retrieval configurations (`dense_only`, `sparse_only`, `hybrid_rrf`, `hybrid_rrf_rerank`) and optional query-rewriting toggle on the frozen `test` split of `eval/golden_set.jsonl`.
- **Why it matters for the CV**: Proves empirically (rather than claiming from defaults) whether RRF hybrid search and FlashRank/Cohere reranking improve Hit@5, Recall@5, and MRR over single-stage dense retrieval, and shows where each fails.
- **Repo-specific context**:
  - `backend/app/infrastructure/qdrant_vector_index.py`: `query()` (dense) and `query_hybrid()` (dense + `MatchText` `scroll()` + RRF `k=60`).
  - `backend/app/rag/retriever.py`: `QdrantActiveVersionRetriever`, `get_retriever()`.
  - `backend/app/rag/reranker.py`: `FlashRankReranker` (`ms-marco-TinyBERT-L-2-v2`), `CohereReranker`, `PassThroughReranker`.
  - `backend/app/chat/query_rewriting.py` & `backend/app/chat/pipeline.py`: `prepare_rag_request_from_components()`.
  - *Required minimal toggles*:
    1. Add `retrieval_mode: Literal["auto", "dense", "sparse", "hybrid"] = "auto"` to `QdrantActiveVersionRetriever` & `get_retriever()` (`backend/app/rag/retriever.py`) so `sparse` skips `embed_query()` and calls `query_hybrid(query_text=query, query_vector=None, ...)`. Default `"auto"` leaves production behavior untouched.
    2. Add `query_rewrite_enabled: bool = True` to `Settings` (`backend/app/shared/config.py`) or inject a pass-through `query_rewriter` in `eval/run_retrieval_ablation.py` via `prepare_rag_request_from_components()`.
- **Concrete steps**:
  1. Get Plan-First approval and add the minimal `retrieval_mode` parameter in `backend/app/rag/retriever.py` (+ unit test in `backend/tests/unit/test_retriever.py`).
  2. Index the Task 1 eval corpus (including `v1` superseded by `v2` so `active_version_ids` mirrors real active-version filtering) into isolated Qdrant collection `rag_documents_eval`.
  3. Build `eval/run_retrieval_ablation.py` evaluating the frozen `test` split (excluding `should_refuse=true` from recall/MRR denominators, or reporting separately) across 4 configs:
     - Config 1: `dense_only` (`top_k=5`)
     - Config 2: `sparse_only` (`top_k=5`)
     - Config 3: `hybrid_rrf` (`HYBRID_RRF_K=60`, `top_k=5`)
     - Config 4: `hybrid_rrf_rerank` (candidate `top_k=15` -> FlashRank `ms-marco-TinyBERT-L-2-v2` -> `top_k=5`; also capture pre-rerank Hit@15)
     - Optionally compare multi-turn/ambiguous subset with vs without `QueryRewriter`.
  4. Output `eval/results/retrieval_ablation_<timestamp>.json` (with metadata, per-case retrieved docs/ranks, overall + per-category + per-language breakdowns, and 95% Wilson CIs) and generate a markdown summary + failure analysis.
- **Files to create or modify**:
  - Modify (minimal, Plan-First): `backend/app/rag/retriever.py`, `backend/tests/unit/test_retriever.py`
  - Create: `eval/run_retrieval_ablation.py`
  - Create: `eval/results/retrieval_ablation_<timestamp>.json`
  - Create: `eval/results/retrieval_ablation_<timestamp>.md`
- **Metrics and exact definitions**:
  - `Hit@5` (and `Hit@15` pre-rerank): fraction of in-scope queries where `>= 1` chunk in top `k` comes from `gold_source_docs` (at matching `version_id` for versioned docs).
  - `Recall@5`: mean over in-scope queries of `|retrieved_gold_docs_at_5 ∩ gold_source_docs| / |gold_source_docs|`.
  - `MRR` (`MRR@5`): mean of `1 / rank_of_first_gold_doc` (`0` if none in top 5).
  - All proportions paired with `n` and 95% Wilson CI; broken down by `category` and `language`.
- **Acceptance criteria**:
  - [ ] Existing `backend/tests/architecture`, `unit`, `integration` stay 100% passing after adding `retrieval_mode`.
  - [ ] All 4 retrieval configs run on the identical frozen `test` split against `rag_documents_eval` (`rag_documents` untouched).
  - [ ] Result JSON contains `git_commit`, `timestamp_utc`, `embedding_model`, `reranker_model`, per-query rank lists, and 95% Wilson CIs.
  - [ ] Short analysis explicitly notes both wins and failure modes (e.g., where Vietnamese without diacritics breaks `MatchText` sparse search).
- **Estimated effort**: 4–5 hours.
- **Dependencies**: Task 1 frozen; owner approval of minimal `retrieval_mode` parameter.
- **Risks/pitfalls**: Qdrant `MatchText` (`TokenizerType.WORD`) is exact-token based and may score poorly on Vietnamese without diacritics or English-over-Vietnamese queries -> document honestly as an observed ablation finding rather than tuning around it.
- **Owner action items**: Approve minimal `retriever.py` change; ensure `EMBEDDING_API_KEY` and Qdrant `rag_documents_eval` are accessible during the run.

---

### Task 3: Answer quality evaluation

- **Goal**: Measure end-to-end answer correctness, faithfulness, and bidirectional refusal accuracy using an independent Judge LLM, calibrated against manual owner grading.
- **Why it matters for the CV**: Separates heuristic string matching from semantic judgment, prevents same-model judge bias, quantifies judge reliability via Cohen's kappa, and catches false refusals on in-scope decoy questions.
- **Repo-specific context**:
  - Existing judge & metrics: `backend/evaluation/scoring/llm_judge.py` (`CustomLlmJudge`) and `backend/evaluation/scoring/ragas_metrics.py` (already separates `expect_refusal` and records `judge_errors` as `None` without heuristic fallback).
  - Generator LLM: `openai/gpt-oss-120b` (`backend/app/rag/llm.py`).
  - Pipeline entry: `answer_question_async` / `prepare_rag_request` (`backend/app/chat/pipeline.py`).
- **Concrete steps**:
  1. Pin exact, versioned judge prompts in `eval/judge_prompts/` (`correctness.txt`, `faithfulness.txt`, `refusal.txt`) with `temperature=0.0` and strict JSON output schemas.
  2. Build `eval/run_answer_eval.py` running the production RAG config (selected from Task 2 or default config, recorded explicitly) on the frozen `test` split:
     - Score in-scope answers (`should_refuse=false`) for binary/graded **Correctness** (covers `key_points`) and **Faithfulness** (all claims supported by retrieved context) using a **different** judge model from `openai/gpt-oss-120b`.
     - Score **Correct Refusal Rate** on `should_refuse=true` AND **False Refusal Rate** on `should_refuse=false` (especially the 8–10 decoy questions).
     - Preserve `judge_error_count` explicitly (`null`, never backfilled).
  3. Export a stratified sample of 15–20 predictions (covering in-scope, decoys, multi-doc, and out-of-scope) into `eval/manual_review_template.csv` (`id, question, key_points, retrieved_context_summary, model_answer, human_correct, human_faithful, human_refused, notes`).
  4. Owner fills in `eval/manual_review_template.csv` blind to judge labels.
  5. Add calibration mode (`--calibrate`) to `eval/run_answer_eval.py` computing percent agreement and Cohen's kappa ($\kappa$) between judge and human labels, writing final report to `eval/results/answer_eval_<timestamp>.json`.
- **Files to create or modify**:
  - Create: `eval/judge_prompts/correctness.txt`, `eval/judge_prompts/faithfulness.txt`, `eval/judge_prompts/refusal.txt`
  - Create: `eval/run_answer_eval.py`
  - Create: `eval/manual_review_template.csv`
  - Create: `eval/results/answer_eval_<timestamp>.json`
  - Create: `eval/results/answer_eval_<timestamp>.md`
- **Metrics and exact definitions**:
  - `Correctness`: fraction of in-scope `test` questions judged as accurately covering `key_points` (with `n`, 95% Wilson CI).
  - `Faithfulness`: fraction of in-scope `test` answers whose claims are fully supported by retrieved chunks (with `n`, 95% Wilson CI).
  - `Correct Refusal Rate`: `TP_refuse / N_should_refuse` (`should_refuse=true`).
  - `False Refusal Rate`: `FP_refuse / N_in_scope` (reported overall and on the decoy subset).
  - `Judge-Human Calibration`: `percent_agreement` and `cohen_kappa` per dimension (`correctness`, `faithfulness`, `refusal`) on the 15–20 manually graded items.
- **Acceptance criteria**:
  - [ ] Judge model ID != generator model ID (`openai/gpt-oss-120b`), `temperature=0.0`, prompts committed in `eval/judge_prompts/`.
  - [ ] `judge_errors` counted separately; zero heuristic fallback into judge metrics.
  - [ ] 15–20 answers manually graded by owner in `eval/manual_review_template.csv`; percent agreement and Cohen's kappa saved in result JSON.
  - [ ] Both `correct_refusal_rate` and `false_refusal_rate` reported with `n` and 95% Wilson CIs.
- **Estimated effort**: 4–5 hours (plus ~45 min owner grading).
- **Dependencies**: Task 1 frozen; Open Question #1 (judge model choice).
- **Risks/pitfalls**: Groq rate limits (TPM/RPM) when running generator + judge back-to-back -> add configurable inter-request delay/backoff and retry budget; LLM judge leniency on partial facts -> check via human calibration $\kappa$.
- **Owner action items**: Select/confirm distinct Judge LLM model & API key; hand-grade 15–20 rows in `eval/manual_review_template.csv`.

---

### Task 4: Latency measurement

- **Goal**: Measure client-observed end-to-end SSE latency and per-stage latency breakdowns across the full golden set under controlled, cache-off conditions.
- **Why it matters for the CV**: Replaces the older `2.90s` (`9`-query sync `chain.invoke`) number with a rigorous SSE client-side benchmark separating TTFT from total response time and pinpointing bottlenecks (rewrite vs retrieval vs rerank vs generation).
- **Repo-specific context**:
  - `POST /chat/stream` in `backend/app/api/routes/chat.py` streams `start` -> `metadata` -> `delta` -> `done`/`error`.
  - Stage timings exist internally via `MetricsRecorder.record_stage_duration(stage=...)` (`backend/app/chat/pipeline.py` records `rewrite`, `multi_query`, `retrieval`, `rerank`, `corrective`, `generation`) and `StreamMetricTracker` (`backend/app/api/streaming/stream_metrics.py`), plus Prometheus `/metrics` (`backend/app/infrastructure/metrics.py`).
  - `SEMANTIC_CACHE_ENABLED` in `backend/app/shared/config.py` defaults to `false`.
- **Concrete steps**:
  1. Start FastAPI backend cleanly (`SEMANTIC_CACHE_ENABLED=false`) pointing to `rag_documents_eval` (or record exact DB/Qdrant deployment mode: cloud vs local Docker).
  2. Build `eval/run_latency.py` acting as a real HTTP/SSE client calling `POST /chat/stream` over the full golden set (`dev` + `test` for throughput/latency distribution, noting `n`):
     - Run `W = 3` warm-up queries (discarded from summary stats, logged separately) to warm connection pools and FlashRank ONNX model.
     - Capture client-side timestamps: `t_submit`, `t_start_frame`, `t_metadata_frame`, `t_first_delta` (`TTFT`), `t_done_frame` (`end_to_end_ms`).
     - Capture server-side stage timings (`rewrite`, `retrieval`, `rerank`, `generation`) via `/metrics` delta or an isolated diagnostic run of `prepare_rag_request` + `astream_rag_answer` (explicitly noting whether stage breakdown was measured in-process vs HTTP SSE so totals stay reconciled).
     - Record hardware (`platform`, CPU model/cores, RAM GB), network assumption (e.g., localhost client -> FastAPI -> cloud Groq/Gemini/Qdrant), all model names, and `semantic_cache_enabled: false`.
  3. Compute `p50`, `p95`, `mean`, `max` for every stage and client-side `TTFT` and `end_to_end`, saving to `eval/results/latency_<timestamp>.json` and `.md`.
- **Files to create or modify**:
  - Create: `eval/run_latency.py`
  - Create: `eval/results/latency_<timestamp>.json`
  - Create: `eval/results/latency_<timestamp>.md`
- **Metrics and exact definitions**:
  - `TTFT (ms)`: `t_first_delta - t_submit` observed at the HTTP SSE client.
  - `End-to-End (ms)`: `t_done_frame - t_submit` observed at the HTTP SSE client.
  - Per-stage (`query_rewrite_ms`, `retrieval_ms`, `rerank_ms`, `llm_ttft_ms`, `llm_total_ms`): `p50`, `p95`, `mean`, `max` across all non-warmup queries (`n = total_questions`, error rate reported separately).
- **Acceptance criteria**:
  - [ ] Runs all questions in `eval/golden_set.jsonl` after `W >= 3` discarded warm-up queries.
  - [ ] Explicitly logs `semantic_cache_enabled: false`, CPU/RAM/OS, network topology, and exact model names in result JSON.
  - [ ] Client-side SSE `TTFT` and `end_to_end` match `POST /chat/stream` wire frames (`start`/`metadata`/`delta`/`done`).
  - [ ] Stage breakdown table rendered in markdown with `p50`, `p95`, `mean`, `max`.
- **Estimated effort**: 3–4 hours.
- **Dependencies**: Task 1 frozen (or finalized question set); running backend + Qdrant/Mongo/Groq/Gemini access.
- **Risks/pitfalls**: Groq transient rate-limit throttling skewing `p95`/`max` -> log HTTP `429`/retry events explicitly and space requests conservatively; FlashRank cold-start inflating query #1 -> explicitly handled by discarding warm-up queries.
- **Owner action items**: Confirm cloud vs `local-infra` Mongo/Qdrant target (Open Question #4) and provide runtime `.env` credentials during run.

---

### Task 5: Text-to-SQL evaluation & AST security audit

- **Goal**: Evaluate the Agentic Text-to-SQL pipeline end-to-end on 20–30 grounded tabular questions (including self-correction and unanswerable cases) and produce a categorized security audit of the `sqlglot` AST guard + DuckDB lockdown.
- **Why it matters for the CV**: Validates that the `run_sql` engine works reliably beyond unit mocks, quantifies how often the agent self-corrects SQL errors vs fails, and turns the 53+ SQL injection payloads into a structured per-category defense table.
- **Repo-specific context**:
  - Agent & SQL modules: `backend/app/chat/orchestrator.py`, `backend/app/chat/agent.py`, `backend/app/documents/excel/{sql_guard.py,sql_service.py,tabular.py}`, `backend/app/infrastructure/duckdb_executor.py`.
  - Existing dataset & fixtures: `backend/evaluation/datasets/agent_sql_golden_set.json` (9 cases), `data/hr_employees_mock.xlsx` (`NhanSu`, 10 rows), `data/prompt/enterprise_it_knowledge_base.xlsx` (`Knowledge Base`, 50 rows).
  - Existing security tests: `backend/tests/unit/test_sql_guard.py` (53 `assert_rejected` payloads across 10 methods) and `backend/tests/unit/test_duckdb_executor.py`.
- **Concrete steps**:
  1. Extend fixtures under `eval/text2sql/fixtures/` (reusing `hr_employees_mock.xlsx`, `enterprise_it_knowledge_base.xlsx`, plus a second HR/budget sheet e.g. `phong_ban` for multi-table `JOIN` ground truth) and create `eval/text2sql/questions.jsonl` with **20–30** questions covering:
     - Simple aggregations (`COUNT`, `SUM`, `AVG`, `MIN`, `MAX`)
     - Filtered aggregations (`WHERE` with Vietnamese strings / `SELECT DISTINCT` lookup)
     - `GROUP BY` + `ORDER BY` + `LIMIT`
     - Multi-table `JOIN`
     - Hybrid `run_sql` + `rag_search`
     - Intentionally tricky schema/column phrasing likely to trigger self-correction
     - Unanswerable / missing-column / out-of-scope tabular questions (~3–4 cases, expected refusal without fabricating numbers)
     - Store `gold_sql` and exact `gold_result` (executed deterministically against DuckDB on fixtures).
  2. Build `eval/text2sql/run_text2sql_eval.py` running `ChatOrchestrator` (`tools_enabled=True`, `agentic_mode=True`, `excel_sql_enabled=True`, `STORAGE_BACKEND=local` or `s3`) over `questions.jsonl`, logging every step in `AgentState.tool_history` (`step`, `sql`, `ok`, `error_code`, `rows`).
  3. Build `eval/text2sql/run_security_audit.py` that:
     - Categorizes all **53** existing payloads from `backend/tests/unit/test_sql_guard.py` into explicit categories (Multi-statement, DDL, DML, PRAGMA/SET, COPY/ATTACH/Extensions, File-reader functions & paths, Table-valued functions, System/Env exfiltration, Unwhitelisted/CTE-shadowing/Qualified schemas, Comment/Case/Whitespace obfuscation).
     - Adds new, clearly tagged (`origin: "new_audit_payload"`) payloads for any missing categories (e.g., Unicode homoglyphs/zero-width spaces, nested CTE shadowing, `UNION` injection into system tables, stacked comments `--` / `/* */`, integer overflow / huge `LIMIT`, DuckDB `PIVOT`/`UNPIVOT` or `SUMMARIZE` / `DESCRIBE` / `SHOW` statements).
     - Executes all payloads through `validate_and_rewrite_sql()` (and `DuckDBSqlExecutor` lockdown where applicable) and reports `rejected / total` per category honestly (flagging any bypasses if discovered).
- **Files to create or modify**:
  - Create: `eval/text2sql/fixtures/` (fixtures + Parquet/table setup)
  - Create: `eval/text2sql/questions.jsonl`
  - Create: `eval/text2sql/run_text2sql_eval.py`
  - Create: `eval/text2sql/run_security_audit.py`
  - Create: `eval/results/text2sql_<timestamp>.json`
  - Create: `eval/results/text2sql_security_<timestamp>.json` & `.md`
- **Metrics and exact definitions**:
  - `Execution Accuracy`: fraction of answerable questions where executed SQL result set matches `gold_result` (set/row-order-insensitive unless `ORDER BY` is required; numeric tolerance `1e-4` for floats).
  - `First-Attempt SQL Success Rate`: fraction succeeding on the first `run_sql` call (`tool_history` shows `ok=True` on first SQL attempt).
  - `Post-Self-Correction Success Rate`: fraction that failed an initial `run_sql` call (`TOOL_INVALID_ARGUMENTS`) and subsequently succeeded within `MAX_AGENT_STEPS = 4`.
  - `Mean / Max Tool-Loop Steps`: across all turns (`AgentState.step_count`).
  - `Timeout / Row-Limit Hit Rate`: fraction triggering `TOOL_TIMEOUT` or `truncated=True` (`200` rows).
  - `Unanswerable Refusal Accuracy`: fraction of unanswerable tabular questions properly refused without fabricated numbers.
  - `Security Rejection Rate`: `rejected / 53` (existing payloads) and `rejected / N_new` (new payloads), broken down per category.
- **Acceptance criteria**:
  - [ ] `20 <= questions <= 30` with verified `gold_result` and owner review complete before live run.
  - [ ] Every existing 53 payload is accounted for in the categorized table (`sum == 53`); new payloads are clearly separated.
  - [ ] Any AST bypass found in new payloads is reported honestly in `eval/results/text2sql_security_<timestamp>.json` (and logged as an issue/fix item, not hidden).
- **Estimated effort**: 5–6 hours.
- **Dependencies**: Task 1 (for hybrid `run_sql` + `rag_search` corpus alignment, otherwise largely independent).
- **Risks/pitfalls**: DuckDB `DESCRIBE` / `SHOW TABLES` / `SUMMARIZE` or nested CTE tricks might parse into unexpected `sqlglot` AST nodes (`exp.Describe`, `exp.Show`, `exp.Summarize`) -> Task 5 audit will explicitly test these and report truthfully.
- **Owner action items**: Review `eval/text2sql/questions.jsonl` before running; approve whether new audit payloads revealing any gaps should be fixed in a follow-up PR before citing 100% rejection.

---

### Task 6: Clean up test counting

- **Goal**: Eliminate ambiguity around `"865+ automated tests"` by establishing 3 mutually exclusive verification buckets and a reproducible collection script.
- **Why it matters for the CV**: Ensures instant, rock-solid answers if an interviewer asks *"How did you count 865? Do OpenAPI schema checks overlap with unit tests?"*.
- **Repo-specific context**:
  - Verified live via Step 0:
    - `backend/tests/architecture`: **9** AST tests (`test_dependency_rules.py`).
    - `backend/tests/unit`: **361** Python unit tests.
    - `backend/tests/integration`: **186** offline integration tests.
    - `frontend/tests/*.test.mjs`: **238** Node tests.
    - `frontend/e2e/*.spec.mts`: **71** Playwright Chromium E2E scenarios.
    - `frontend/tests/verify-api-contract.mjs`: **64** OpenAPI REST/SSE/health schema TypeScript parity checks (**zero overlap** with `238` Node tests because `npm.cmd test` only globs `tests/*.test.mjs`).
- **Concrete steps**:
  1. Create `scripts/count_tests.py` using actual collection/parser output (no hardcoded numbers!):
     - Backend: run `unittest.TestLoader().discover(...)` (using `backend/tests/_test_env.py` and `backend/` on `sys.path`) over `tests/architecture`, `tests/unit`, `tests/integration`.
     - Frontend unit: parse `node --test --reporter=spec` or run `node --test tests/*.test.mjs` summary output (or dry-count / run fast offline suite).
     - Frontend E2E: run `npx.cmd playwright test --list` and parse `Total: N tests in M files`.
     - Contract checks: parse schema count from `frontend/tests/verify-api-contract.mjs` output (`PASS: N REST/SSE/health schemas`).
  2. Define 3 strict non-overlapping buckets:
     - **Bucket 1 — Behavioral Tests (`856` total)**: `785` unit/integration (`361` Python unit + `186` Python integration + `238` Node unit) + `71` Playwright E2E.
     - **Bucket 2 — Architecture Checks (`9` total)**: AST package-boundary tests (`backend/tests/architecture`).
     - **Bucket 3 — Contract Checks (`64` total)**: OpenAPI-to-TypeScript DTO & SSE schema parity validations (`frontend/tests/verify-api-contract.mjs`).
     - *(Total across all 3 buckets = `929` checks; or `865` tests if counting Behavioral + AST Architecture tests excluding the 64 schema validations.)*
  3. Document the exact commands, non-overlap proof, and recommended CV wording in `docs/TESTING.md`.
- **Files to create or modify**:
  - Create: `scripts/count_tests.py`
  - Create: `docs/TESTING.md`
  - Optional: add `count-tests` target in `Makefile` (Task 7)
- **Metrics and exact definitions**:
  - `behavioral_unit_integration_count`, `behavioral_e2e_count`, `architecture_ast_count`, `contract_schema_count`, `total_non_overlapping_checks`, `overlap_verified_zero: true`.
- **Acceptance criteria**:
  - [ ] `python scripts/count_tests.py` runs deterministically without network/cloud creds and prints JSON + table matching live repo files.
  - [ ] Non-overlap between `238` Node tests and `64` OpenAPI validations is explicitly verified and documented in `docs/TESTING.md`.
  - [ ] `docs/TESTING.md` provides exact CV-safe wording options (e.g., *"856 behavioral tests (785 unit/integration, 71 Playwright E2E), 9 AST architecture checks, and 64 OpenAPI contract validations"*).
- **Estimated effort**: 2 hours.
- **Dependencies**: None (can run immediately in parallel with Task 1).
- **Risks/pitfalls**: Windows Python launcher (`py`) vs `.venv\Scripts\python.exe` -> `scripts/count_tests.py` should detect `sys.executable` cleanly and invoke `npm.cmd` / `npx.cmd` on Windows (`shell=False` with `shutil.which`).
- **Owner action items**: None.

---

### Task 7: Reproducibility packaging

- **Goal**: Package all evaluation runners, datasets, committed JSON results, and a unified `EVALUATION.md` report behind a single reproducible CLI/Makefile entrypoint.
- **Why it matters for the CV**: Allows any interviewer or reviewer inspecting the GitHub repo to verify every CV number back to an exact JSON artifact and rerun the suite (full or `--quick` mode) with one command.
- **Repo-specific context**:
  - Root `README.md` currently links to `backend/README.md`, `frontend/README.md`, `docs/DEMO-RUNBOOK.md`, `docs/README.md`, but has no root `Makefile` or `EVALUATION.md`.
  - Existing runners live under `backend/evaluation/runner/` (`eval_cli.py`, `eval_agent_cli.py`, `benchmark_matrix.py`).
- **Concrete steps**:
  1. Create a cross-platform `Makefile` (and/or `eval/run_all.py` wrapper for Windows PowerShell compatibility where `make` may not be installed) supporting:
     - `eval-validate` (Task 1 schema check + Task 6 `scripts/count_tests.py`)
     - `eval-retrieval` (Task 2)
     - `eval-answer` (Task 3)
     - `eval-latency` (Task 4)
     - `eval-text2sql` (Task 5)
     - `eval-all` and `eval-quick` (`--quick` runs `dev` split + offline security + test counting for fast sanity checks; clearly stamped `quick_mode: true`, not for final CV numbers).
  2. Commit all final result JSONs under `eval/results/`.
  3. Write `EVALUATION.md` at repository root containing:
     - Corpus & datasets summary (`eval/golden_set.jsonl`, `eval/text2sql/questions.jsonl`)
     - Exact metric definitions & 95% Wilson CI methodology
     - Step-by-step reproduction commands (including Windows PowerShell equivalents)
     - Results tables (Retrieval Ablation, Answer Quality & Human Calibration $\kappa$, E2E SSE & Stage Latency, Text-to-SQL & AST Security)
     - Limitations section (corpus size, synthetic docs, self-written questions, LLM-judge bias, single-region network latency)
     - **"Numbers safe to cite"** section mapping every CV-ready claim 1-to-1 to its `eval/results/*.json` file path.
  4. Add a concise **Evaluation** section to root `README.md` linking to `EVALUATION.md` and `docs/TESTING.md`.
- **Files to create or modify**:
  - Create: `Makefile`, `eval/run_all.py`
  - Create: `EVALUATION.md`
  - Modify: `README.md` (add link section only)
- **Metrics and exact definitions**:
  - Cross-referenced directly from `eval/results/*.json` generated in Tasks 2–6; zero unbacked numbers permitted.
- **Acceptance criteria**:
  - [ ] `python eval/run_all.py --quick` (and `make eval-quick` if `make` installed) succeeds end-to-end.
  - [ ] Every single number in `EVALUATION.md` cites a committed `eval/results/*.json` path in the repo.
  - [ ] Root `README.md` links cleanly to `EVALUATION.md` and `docs/TESTING.md`.
- **Estimated effort**: 3–4 hours.
- **Dependencies**: Tasks 1–6 completed and results committed.
- **Risks/pitfalls**: Windows environments often lack GNU `make` -> providing `python eval/run_all.py` alongside `Makefile` ensures 100% reproducibility on Windows and Linux/macOS CI.
- **Owner action items**: Final review of `EVALUATION.md` "Numbers safe to cite" before copying numbers onto CV.

---

## 6. Owner action items (consolidated checklist)

- [x] **Open Question #1**: Judge LLM selected (`gemini-2.5-flash` via Google AI Studio: `JUDGE_BASE_URL`, `JUDGE_LLM_MODEL`, `JUDGE_API_KEY` in `.env`).
- [x] **Open Question #2**: Confirmed root `eval/` layout alongside existing `backend/evaluation/`.
- [x] **Open Question #3**: Confirmed including `data/documents/research_paper_{1,2}*.pdf` in the eval corpus.
- [x] **Open Question #4**: Confirmed running Task 4 & Task 5 locally against local fixtures / local infra.
- [x] **Open Question #5**: Approved minimal, default-preserving ablation toggles (`retrieval_mode` in `backend/app/rag/retriever.py` and `query_rewrite_enabled` in `backend/app/shared/config.py`).
- [x] **Open Question #6**: Confirmed `SEMANTIC_CACHE_ENABLED=false` for Task 4 cold-cache latency baseline.
- [ ] **Task 1 Gate**: Review every `needs_human_review: true` question in `eval/golden_set.jsonl`, mark approved (`false`), and commit the frozen `test` split before any Task 2/3/4 run.
- [ ] **Task 3 Calibration**: Manually grade the 15–20 sampled answers in `eval/manual_review_template.csv` blind to judge outputs.
- [ ] **Task 5 Review**: Review `eval/text2sql/questions.jsonl`; decide whether any newly discovered AST guard edge cases (if found) should be patched before publishing security numbers.
- [ ] **Task 7 Sign-off**: Review `EVALUATION.md` ("Numbers safe to cite" + Limitations) before updating CV.

---

## 7. CV-ready results template

*(Fill strictly from committed result JSONs after Tasks 2–6 complete. Do not pre-fill.)*

| CV Metric / Claim | Value (with `n` & 95% Wilson CI where applicable) | Backing Result File |
| :--- | :--- | :--- |
| Hit@5 — Dense only | `__%` (`__/__`, CI `[__, __]`) | `eval/results/retrieval_ablation_<timestamp>.json` |
| Hit@5 — Sparse only | `__%` (`__/__`, CI `[__, __]`) | `eval/results/retrieval_ablation_<timestamp>.json` |
| Hit@5 — Hybrid RRF (`k=60`) | `__%` (`__/__`, CI `[__, __]`) | `eval/results/retrieval_ablation_<timestamp>.json` |
| Hit@5 — Hybrid RRF + Rerank (`15 -> 5`) | `__%` (`__/__`, CI `[__, __]`) | `eval/results/retrieval_ablation_<timestamp>.json` |
| Recall@5 / MRR — Hybrid RRF + Rerank | `__` / `__` (`n=__`) | `eval/results/retrieval_ablation_<timestamp>.json` |
| Answer Correctness (Independent Judge) | `__%` (`__/__`, CI `[__, __]`) | `eval/results/answer_eval_<timestamp>.json` |
| Answer Faithfulness (Independent Judge) | `__%` (`__/__`, CI `[__, __]`) | `eval/results/answer_eval_<timestamp>.json` |
| Correct Refusal Rate (`should_refuse=true`) | `__%` (`__/__`, CI `[__, __]`) | `eval/results/answer_eval_<timestamp>.json` |
| False Refusal Rate (In-scope & Decoys) | `__%` (`__/__`, CI `[__, __]`) | `eval/results/answer_eval_<timestamp>.json` |
| Judge–Human Agreement / Cohen's $\kappa$ | `__%` / $\kappa = \_\_$ (`n=__`) | `eval/results/answer_eval_<timestamp>.json` |
| SSE Client TTFT (`p50` / `p95` / `mean`) | `__ms` / `__ms` / `__ms` (`n=__`) | `eval/results/latency_<timestamp>.json` |
| SSE Client End-to-End (`p50` / `p95` / `mean`) | `__ms` / `__ms` / `__ms` (`n=__`) | `eval/results/latency_<timestamp>.json` |
| Text-to-SQL Execution Accuracy | `__%` (`__/__`, CI `[__, __]`) | `eval/results/text2sql_<timestamp>.json` |
| Text-to-SQL First-Attempt vs Self-Corrected | `__%` -> `__%` (mean `__` steps) | `eval/results/text2sql_<timestamp>.json` |
| SQL AST Guard Rejection (Existing 53 / New) | `__/53` / `__/__` | `eval/results/text2sql_security_<timestamp>.json` |
| Behavioral Tests (Unit/Integration + E2E) | `__` (`__` + `__`) | `docs/TESTING.md` (`scripts/count_tests.py`) |
| Architecture AST & OpenAPI Contract Checks | `__` AST + `__` OpenAPI schemas | `docs/TESTING.md` (`scripts/count_tests.py`) |

---

## 8. Definition of Done

- [ ] `eval/golden_set.jsonl` (40–60 questions) reviewed by owner, validated, and `test` split frozen in git before running Tasks 2–4.
- [ ] Tasks 2, 3, 4, 5 executed against the frozen datasets with zero post-hoc question/prompt tuning on `test`; raw JSON outputs committed under `eval/results/` with full metadata (`git_commit`, timestamps, model names, machine specs, seeds).
- [ ] Human calibration (`15–20` samples) completed and Cohen's $\kappa$ recorded in `eval/results/answer_eval_<timestamp>.json`.
- [ ] `scripts/count_tests.py` and `docs/TESTING.md` establish exact non-overlapping test counts verified from live collection.
- [ ] `eval/run_all.py` / `Makefile` reproduces the suite cleanly, `EVALUATION.md` documents all metrics, backing files, and limitations, and `README.md` links to `EVALUATION.md`.
- [ ] All existing backend (`architecture`, `unit`, `integration`) and frontend (`lint`, `typecheck`, `test`, `test:contract`) checks pass after any minimal ablation toggle changes.
