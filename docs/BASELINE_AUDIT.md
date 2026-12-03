# BASELINE AUDIT — RAG WORKSPACE

> **Ngày kiểm toán:** 2026-11-27  
> **Nhánh Git kiểm toán:** `feat/hr-dashboard-analytics-chat` (HEAD: `31f2bf8`)  
> **Phạm vi:** Audit toàn diện mã nguồn, cấu hình, tài liệu và kết quả kiểm thử hiện có trước khi triển khai 5 giai đoạn: (1) RAG & Agent Evaluation, (2) Reliability & Security, (3) Observability, (4) Deployment & Testing, (5) Documentation & Demo.  
> **Nguyên tắc:** Chỉ audit (read-only), không sửa mã nguồn, không thay đổi cấu hình, không chạy live LLM/cloud mutations.

---

## 1. Tổng quan trạng thái hiện tại của dự án

### 1.1 Kiến trúc & hiện trạng kho mã nguồn
- **Backend (`backend/app/`):** FastAPI Modular Monolith theo Hexagonal Architecture (`api/`, `chat/`, `conversations/`, `documents/`, `rag/`, `tool_use/`, `infrastructure/`, `shared/`, `workers/`), sử dụng Groq LLM (`openai/gpt-oss-120b`), Google Gemini Embeddings (`gemini-embedding-001`), MongoDB Atlas, Qdrant Cloud, Local/S3 raw storage, DuckDB + PyArrow + `sqlglot` cho Excel SQL analytics (`run_sql`), và Redis + ARQ cho async ingestion/cache/rate-limit.
- **Frontend (`frontend/`):** Next.js 16.4 (App Router), React 19.3, TypeScript, Tailwind CSS v4, Base UI. Tách biệt hai surface:
  - **RAG Workspace (`app/(workspace)/`):** `/chat`, `/chat/[sessionId]`, `/documents` kèm SSE streaming, citation drawer, document lifecycle, message attachments, và `DocumentScopeSelector`.
  - **HR Policy & Support Demo Portal (`app/hr/`):** `/hr`, `/hr/documents`, `/hr/guide` kèm dashboard analytics (mock fixtures + live document stats), HR Chatbot widget tích hợp `ui_context`/`dashboard_snapshot`, và interactive tour.
- **Trạng thái Git working tree hiện tại (Dirty):**
  - Staged: `.gitattributes`, `.githooks/commit-msg`, `.githooks/pre-commit`.
  - Unstaged modified: `GEMINI.md`, `backend/app/documents/excel/sql_service.py` (sửa lỗi `ImportError`: `DocumentRepository` → `MongoDocumentRepository` chưa commit), `backend/tests/integration/test_chat_sql_routing.py`.

### 1.2 Kết quả chạy kiểm thử thực tế tại thời điểm Audit (Baseline Verification Snapshot)

| Nhóm kiểm thử | Lệnh thực thi | Kết quả thực tế | Ghi chú quan trọng |
| :--- | :--- | :--- | :--- |
| Backend Architecture AST | `python -m unittest discover -s tests/architecture -v` | **PASS (9/9)** | Chỉ quét module-level imports; bỏ qua deferred imports trong thân hàm |
| Backend Unit (với `.env` local hiện tại) | `python -m unittest discover -s tests/unit -v` | **FAIL (332 ran: 31 fail, 9 error)** | Toàn bộ 40 lỗi rơi vào `test_chat_orchestration.py` do rò rỉ feature flags từ `.env` local |
| Backend Unit (với CI defaults theo `.env.example`) | `python -m unittest discover -s tests/unit -v` (flags=`false`, `STORAGE_BACKEND=local`) | **PASS (332/332)** | Xác nhận code xanh dưới cấu hình mặc định CI |
| Backend Integration (với `.env` local hiện tại) | `python -m unittest discover -s tests/integration -v` | **FAIL (181 ran: 58 fail, 13 error)** | Lỗi ở 7 file test do phụ thuộc global `settings` từ `.env` |
| Backend Integration (với CI defaults) | `python -m unittest discover -s tests/integration -v` (flags=`false`, `STORAGE_BACKEND=local`) | **PASS (181/181)** | 20 file `test_*.py`; 16 file `smoke_*.py` không nằm trong `unittest discover` |
| Backend Offline Smoke | `smoke_sse_schema.py`, `smoke_context_budget.py`, `smoke_query_rewriting.py` | **PASS (3/3)** | `smoke_provider_stream.py` là live smoke nên không chạy |
| Backend Integrity | `pip check` & `python -m compileall -q app tests evaluation scripts` | **PASS (0 error)** | `langfuse` và `cohere` chưa có trong `backend/requirements.txt` |
| Frontend API Contract | `npm.cmd run test:contract` | **PASS (63 schemas)** | Kiểm tra 1-1 với FastAPI OpenAPI |
| Frontend Typecheck & Lint | `npm.cmd run typecheck` & `npm.cmd run lint` | **PASS (0 errors)** | `tsc --noEmit` và `eslint` sạch |
| Frontend Unit Tests | `npm.cmd test` (29 file `*.test.mjs`) | **PASS (237/237)** | Yêu cầu bind loopback `127.0.0.1` cho `qa-mock-api` |
| Frontend Production Build | `npx.cmd next build --webpack` | **NOT VERIFIED (Sandbox EPERM)** | Bị chặn bởi lỗi `EPERM: mkdir` trong `frontend/.next` trên Windows sandbox |
| Frontend E2E (Playwright) | `npm.cmd run test:e2e` (8 file `*.spec.mts`) | **NOT RUN** | Không có test E2E nào bao phủ `/hr/*` |
| Docker Compose Validation | `docker compose config` | **NOT VERIFIED (Host/CLI error)** | Docker CLI báo `Access is denied` trên `.docker/config.json` trong sandbox |

### 1.3 Nhận định tổng thể
Hệ thống đã xây dựng được **lõi RAG Workspace, Document Versioning, SSE Streaming, Excel SQL (`run_sql`/DuckDB/sqlglot) và HR Demo Portal khá vững chắc** với >760 offline tests xanh khi chạy đúng cấu hình mặc định. Tuy nhiên, **nhiều tính năng nâng cao trong `task/Task.md` đã được đánh dấu `[x]` nhưng thực tế mới dừng ở mức module độc lập + unit test mock, chưa nối dây (wired) hoàn chỉnh hoặc còn lỗi nghiêm trọng khi bật feature flags thật**:
- **Agentic Mode:** `rag_search` luôn trả rỗng (0 chunks) khi chạy thật do `PreparedChatAnswer.active_version_ids` không được nạp; `session_scope` đọc nhầm thuộc tính `.retrieval_scope` thay vì `.scope`; `query_excel_table` khai báo schema cho LLM nhưng không đăng ký handler trong `routes/chat.py`.
- **Auth/RBAC & Semantic Cache:** `POST /auth/register` cho phép tự gán quyền `admin`; nhiều endpoint (`/documents`, `/preview`, `PUT`, `re-index`, `POST/GET /sessions`, `/chat` session/attachment ownership) thiếu kiểm tra auth/IDOR; Qdrant Access-aware Retrieval chưa nối ở cả ingestion lẫn retrieval; `SemanticCache` chỉ có hook `invalidate_all()` nhưng chưa bao giờ gọi `get()`/`set()` trong luồng chat.
- **Corrective RAG:** `pipeline.py` chỉ khởi tạo `CorrectiveRagRunner` heuristic, bỏ qua `corrective_grader_model`, `TavilyWebSearchProvider`, và không hề gọi `EvidenceEvaluator`.
- **Observability & Reliability:** `GET /health/dependencies` gọi `connect_all()` đóng luôn shared `MongoClient`/`QdrantClient` đang phục vụ request đồng thời; không có structured JSON logging, correlation ID hay Prometheus/OTel metrics; `langfuse` thiếu trong `requirements.txt` và `tracer` không được truyền vào các luồng non-tool/stateless.

---

## 2. Bảng Audit chi tiết theo 5 giai đoạn

> **Quy ước trạng thái:**
> - **Verified:** Đã có code, có test và đã chạy xác nhận hoạt động thực tế trong audit (hoặc có báo cáo chạy thật kiểm chứng được).
> - **Tested:** Đã có code và có test tự động (nhưng mới test qua mock/offline hoặc chưa kiểm chứng end-to-end thực tế).
> - **Implemented:** Đã có source code nhưng chưa có test riêng hoặc chưa chạy kiểm chứng.
> - **Partially Implemented:** Mới hoàn thành một phần (ví dụ có adapter/primitive nhưng chưa wire end-to-end hoặc còn bug nghiêm trọng).
> - **Missing:** Chưa triển khai.
> - **Not Applicable:** Không cần thiết trong phạm vi hiện tại.

### Giai đoạn 1: RAG & Agent Evaluation

| Hạng mục | Trạng thái | Tóm tắt hiện trạng |
| :--- | :--- | :--- |
| 1.1 Deterministic Evaluation Metrics (`metrics.py`, `history_eval.py`) | **Verified** | Có unit test pass; đã từng chạy live với Qdrant eval collection (10/2026) |
| 1.2 RAGAS-aligned Scorer (`ragas_metrics.py`) | **Partially Implemented** | Chỉ triển khai heuristic token-overlap tự viết (có hook `llm_judge` nhưng chưa có LLM judge implementation thực tế và không cài thư viện `ragas`) |
| 1.3 Offline Baseline Eval Runner (`baseline_eval.py`) | **Partially Implemented** | Chỉ đo `_offline_retrieve` (keyword overlap đơn giản trên 3 file `.md`, không chạy `QdrantActiveVersionRetriever`/Hybrid/Rerank/LLM thật); kết quả `phase1_baseline.md` là từ mock extractive baseline |
| 1.4 Live Qdrant Eval CLIs (`eval_cli.py`, `eval_history_cli.py`) | **Tested** | Hỗ trợ `rag_documents_eval` độc lập; chưa cập nhật để chạy `ChatOrchestrator`, Corrective RAG, Agentic Mode hay Excel SQL (`run_sql`) |
| 1.5 Golden Dataset Coverage (`golden_set.json`, `history_golden_set.json`) | **Partially Implemented** | Rất nhỏ (9 cases đơn lượt + 5 cases multi-turn, chỉ trên 3 file markdown kỹ thuật); thiếu hoàn toàn dataset cho HR domain, PDF, Excel SQL, multi-step Agentic, và prompt injection |
| 1.6 Agent & Tool Trajectory Evaluation (Tool accuracy, SQL correctness, step efficiency) | **Missing** | Chưa có bộ eval đánh giá độ chính xác chọn tool (`rag_search`, `run_sql`, `count_documents`, `list_documents`), SQL execution accuracy, hay chi phí từng bước Agent |
| 1.7 Comparative Benchmark Matrix (Config A vs B vs C & Cost/1000 queries) | **Missing** | Phase 6 trong `task/Task.md` chưa làm; `docs/evaluation/FINAL-EVALUATION-REPORT.md` chưa tồn tại |
| 1.8 Corrective RAG & Evidence Evaluator Wiring | **Partially Implemented** | Có module `corrective.py` + unit test, nhưng `pipeline.py` bỏ qua LLM grader, web fallback (`TavilyWebSearchProvider`) và `EvidenceEvaluator` |
| 1.9 Agentic Orchestrator Production Wiring | **Partially Implemented** | Unit test mock pass, nhưng production path có 3 lỗi nghiêm trọng (`active_version_ids=()`, `.retrieval_scope` sai tên thuộc tính, `query_excel_table` thiếu handler) |

### Giai đoạn 2: Reliability & Security

| Hạng mục | Trạng thái | Tóm tắt hiện trạng |
| :--- | :--- | :--- |
| 2.1 Auth & JWT (`shared/auth.py`, `routes/auth.py`, `dependencies/auth.py`) | **Partially Implemented** | Có PBKDF2 + HS256 JWT + `/auth/*`, nhưng có lỗ hổng tự đăng ký `admin`, thiếu `users` unique index, `JWT_SECRET_KEY` có default yếu không bị chặn khi `AUTH_ENABLED=true`, thiếu token revocation/rotation & `tenant_id` propagation |
| 2.2 Endpoint RBAC & IDOR Protection (`/documents`, `/sessions`, `/chat`) | **Partially Implemented** | `require_roles` chưa gắn vào route nào; `GET /documents`, `/preview`, `PUT`, `/re-index`, `POST/GET /sessions` không yêu cầu auth; `/chat` & `/chat/stream` không kiểm tra quyền sở hữu `session_id` hay `attachments` |
| 2.3 Access-aware Vector Retrieval (Qdrant RBAC Filter) | **Partially Implemented** | Chỉ có ở `VectorRecord`/`VectorFilter`/`QdrantVectorIndex._to_qdrant_filter` + unit test; **chưa nối** vào `build_vector_records`, `QdrantActiveVersionRetriever`, và thiếu Qdrant payload index cho `owner_id`/`allowed_roles` |
| 2.4 Excel SQL Security (`sql_guard.py`, `duckdb_executor.py`, `sql_service.py`) | **Tested** | Thiết kế defense-in-depth rất tốt (sqlglot AST whitelist, DuckDB `lock_configuration`, `disabled_filesystems='LocalFileSystem'`, S3 read-only credential tách biệt, RBAC catalog, audit log); tuy nhiên chưa verify live S3 + còn lỗi `.retrieval_scope` ở orchestrator |
| 2.5 Upload & Input Validation (XLSX vs PDF/TXT/MD) | **Partially Implemented** | `.xlsx` có validation xuất sắc (10 MiB, zip-bomb, macro block, formula literal); nhưng `.pdf`/`.txt`/`.md` dùng `await file.read()` **không giới hạn dung lượng** (nguy cơ OOM/DoS) |
| 2.6 Rate Limiting (`RedisRateLimiter`, `_enforce_rate_limit`) | **Partially Implemented** | Đã gắn vào `/chat` & `/chat/stream`; chưa gắn vào `/auth/*` hay `/documents/upload`; Redis `incr`+`expire` không atomic và fail-open |
| 2.7 RBAC-aware Semantic Cache (`RedisSemanticCache`) | **Partially Implemented** | Đã có adapter + unit test + hook `invalidate_all()` ở `documents.py`/`ingestion_worker.py`, nhưng **chưa bao giờ gọi `get()`/`set()`** trong `/chat` hoặc `pipeline.py` |
| 2.8 Dependency Health & Connection Pool Safety (`/health/dependencies`) | **Partially Implemented** | Trả 200/503 không lộ secret, nhưng gọi `connect_all()` đóng/mở lại shared `MongoClient`/`QdrantClient` trên mọi lần probe (race condition); chưa kiểm tra Redis/S3 |
| 2.9 LLM/Embedding Resilience (Timeouts, Retries, Circuit Breaker) | **Partially Implemented** | Có turn/stream/selector/tool deadlines trong `orchestrator.py` & `chat.py`, nhưng `get_llm()` & `get_embeddings()` không cấu hình timeout/retry chuẩn, không có circuit breaker |
| 2.10 Prompt Injection & Output Guardrails | **Partially Implemented** | Có system instruction chống thực thi function giả và giới hạn độ dài `chat_max_answer_chars`, nhưng chưa có bộ lọc prompt injection/PII redaction chuyên biệt (ngoại trừ pattern lọc cột nhạy cảm khi selective embedding Excel) |
| 2.11 CORS & HTTP Security Headers | **Partially Implemented** | `main.py` hardcode `localhost:3000`/`127.0.0.1:3000` (không đọc từ env); không có security headers middleware (`X-Content-Type-Options`, `X-Frame-Options`, `HSTS`, CSP) |
| 2.12 Pre-commit Secret Scanning (`.githooks/pre-commit`) | **Implemented** | Có hook quét API keys/MongoDB URI/`.env` (đang staged, chưa commit; phụ thuộc `core.hooksPath` của dev) |
| 2.13 Secret Hygiene in Config (`config.py`) | **Partially Implemented** | Đa số dùng `SecretStr`, nhưng `embedding_api_key` vẫn là plain `str` (`config.py:35`) |

### Giai đoạn 3: Observability

| Hạng mục | Trạng thái | Tóm tắt hiện trạng |
| :--- | :--- | :--- |
| 3.1 Tracing Port & Langfuse Adapter (`shared/observability.py`, `infrastructure/observability.py`) | **Partially Implemented** | Port + adapter + unit test mock pass, nhưng `langfuse` **thiếu trong `backend/requirements.txt`**; `chat.py` không truyền `tracer` cho stateless/non-tool paths; `pipeline.py:153` không dùng `with active_trace:` nên trace không gọi `update()` |
| 3.2 SSE Stream Metrics (`stream_metrics.py`) | **Verified** | Đo `first_event_ms`, `first_content_ms`, `total_latency_ms`, `delta_count`, `outcome`; an toàn không log prompt/secret; chỉ áp dụng cho `/chat/stream` |
| 3.3 Excel SQL Structured Audit Log (`sql_service.py`) | **Tested** | Ghi structured log (`OK`/`GUARD_REJECTED`/`TIMEOUT`/`ERROR`) kèm metadata, không rò rỉ dữ liệu hàng/credentials |
| 3.4 Structured JSON Application Logging | **Missing** | Không có cấu hình logging tập trung (JSON formatter, log levels theo env); chỉ 6 module gọi `logging.getLogger(__name__)` rời rạc |
| 3.5 Request / Correlation ID Middleware (`X-Request-ID`) | **Missing** | `request_id` chỉ sinh cục bộ trong `/chat` và `/chat/stream`; không có HTTP middleware gắn `X-Request-ID` xuyên suốt response header và toàn bộ log/trace của mọi endpoint |
| 3.6 Prometheus Metrics / OpenTelemetry (`/metrics`) | **Missing** | Không có endpoint `/metrics`, không có HTTP latency histograms, error-rate counters, cache hit-rate metrics, hay OTel exporter |
| 3.7 SSE Real-time Status Events (`status` frame cho Corrective/Agentic) | **Partially Implemented** | Đã định nghĩa `ChatStatusEvent`/`SSEStatusEvent`/`status_frame`, nhưng `routes/chat.py` không phát ra `status` event và `orchestrator.py` không truyền `on_status` vào `AgenticRunner` |
| 3.8 Frontend Service Health Panel (`service-health.tsx`) | **Verified** | Hiển thị trạng thái API/MongoDB/Qdrant và cảnh báo rõ Groq chưa được kiểm tra |

### Giai đoạn 4: Deployment & Testing

| Hạng mục | Trạng thái | Tóm tắt hiện trạng |
| :--- | :--- | :--- |
| 4.1 Backend Architecture / Unit / Integration / Smoke Suites | **Verified** | 9 arch + 332 unit + 181 integration + 3 offline smoke **PASS 100% dưới CI defaults**, nhưng **FAIL 111 tests** khi chạy local với `.env` bật feature flags (test isolation defect) |
| 4.2 Legacy Integration Smoke Scripts (`backend/tests/integration/smoke_*.py`) | **Implemented** | 16 file `smoke_*.py` tồn tại nhưng bị bỏ sót khỏi `unittest discover` và CI |
| 4.3 Frontend Unit & OpenAPI Contract Tests | **Verified** | 237/237 Node tests + 63 OpenAPI schema contract checks + `tsc` + `eslint` **PASS 100%** |
| 4.4 Frontend Playwright E2E Suite (`frontend/e2e/`) | **Tested** | 8 file `*.spec.mts` chạy với mock server; chưa chạy lại trong audit này; **không có** E2E cho `/hr/*`, `DocumentScopeSelector`, hay Auth |
| 4.5 GitHub Actions CI (`backend-ci.yml`, `frontend-ci.yml`) | **Partially Implemented** | Chạy arch/unit/integration/smoke, lint/typecheck/test/contract/build; **thiếu** Docker build check, Playwright E2E, security/dependency audit (`pip-audit`/`npm audit`), và test matrix với feature flags bật |
| 4.6 Containerization (`backend/Dockerfile`, `frontend/Dockerfile`) | **Partially Implemented** | Có Dockerfile cho BE (cài sẵn DuckDB `httpfs`) và FE, nhưng cả 2 chạy **root**, BE giữ `build-essential` trong runtime image (single-stage), FE copy toàn bộ `node_modules` gồm devDependencies thay vì `standalone`, thiếu `HEALTHCHECK` trong Dockerfile |
| 4.7 Local Orchestration (`docker-compose.yml`) | **Partially Implemented** | Có `backend`, `frontend`, `redis` + profile `local-infra` (`qdrant`, `mongo`), nhưng thiếu service **ARQ ingestion worker**, `qdrant` dùng tag `:latest`, `QDRANT_URL` validator chặn `http://qdrant:6333`, thiếu `restart` policy |
| 4.8 Production Deployment Assets (Reverse Proxy / Nginx SSE / Prod Compose) | **Missing** | Chưa có Nginx/Caddy config (tắt buffering cho `/chat/stream`), chưa có `docker-compose.prod.yml`, chưa có tài liệu migration Local → S3 |
| 4.9 Async Ingestion Worker (`ingestion_worker.py`, `ingestion_queue.py`) | **Tested** | Có ARQ worker + unit test offline (`test_async_ingestion.py`), nhưng chưa có service trong `docker-compose.yml` và chưa verify end-to-end với Redis thật |

### Giai đoạn 5: Documentation & Demo

| Hạng mục | Trạng thái | Tóm tắt hiện trạng |
| :--- | :--- | :--- |
| 5.1 Root & Backend Documentation (`README.md`, `backend/README.md`) | **Partially Implemented** | Đã lỗi thời: vẫn ghi "Single-user MVP", thiếu Auth/RBAC, Agentic Mode, Corrective RAG, S3 Storage, DuckDB Excel SQL, Async ARQ Worker, Langfuse, Docker Compose, HR Portal; sai số lượng tests (ghi 251 BE / 210 FE thay vì 522 BE / 237 FE) |
| 5.2 Frontend Documentation (`frontend/README.md`) | **Partially Implemented** | Có mô tả `/hr/*`, mock mode, SSE, preview; nhưng vẫn ghi sai số test (210 thay vì 237) và ghi "custom scope selection UI is not implemented" dù `DocumentScopeSelector` đã có trong `chat-preview.tsx` |
| 5.3 Architecture & Refactoring Docs (`docs/refactoring/`, `docs/audits/`, `docs/README.md`) | **Verified** | Rất đầy đủ cho giai đoạn Refactoring R0–R4 và F1–F8, nhưng chưa cập nhật các kiến trúc mới (Excel SQL/S3/DuckDB, HR Portal, Auth/Cache/Worker) |
| 5.4 Task Tracking vs Reality Alignment (`task/Task.md`) | **Partially Implemented** | `task/Task.md` đánh dấu `[x]` toàn bộ Phase 1–4 & 5.1–5.2 dù nhiều hạng mục mới chỉ unit-mock chưa nối dây thực tế |
| 5.5 Provider-Free Demo Mode (`qa-mock-api.mjs`, `demo-smoke.mjs`, `frontend-demo-readiness.md`) | **Tested** | Kịch bản mock local có sẵn và từng pass F8-03; nhưng mock server/smoke script là từ giai đoạn trước HR Portal & Excel SQL |
| 5.6 HR Policy & Support Demo Portal (`/hr`, `/hr/documents`, `/hr/guide`, Guided Tour) | **Tested** | Giao diện, domain logic, tour, dashboard snapshot context đã có + unit/SSR tests (`hr-domain.test.mjs`, `hr-shell.test.mjs`, `hr-ui.test.mjs`) pass; chưa có Playwright E2E hay kịch bản demo end-to-end tổng hợp cả Excel SQL |
| 5.7 Demo Datasets & Sample Prompts (`data/documents/`, `data/hr_employees_mock.xlsx`, `data/prompt/`) | **Implemented** | Đã có file mẫu PDF/TXT/XLSX và prompt mẫu; chưa có script seed tự động chuẩn hóa cho buổi demo toàn diện |
| 5.8 Frontend Auth UI & Inline PDF Viewer (Phase 5.3–5.4) | **Missing** | Không có màn hình Login/Token handling trên Frontend (khi bật `AUTH_ENABLED=true` frontend không gọi được API); chưa có endpoint stream PDF gốc và inline PDF viewer |

---

## 3. Bằng chứng chi tiết cho từng trạng thái

### 3.1 Bằng chứng Giai đoạn 1 — RAG & Agent Evaluation
- **RAGAS scorer chỉ là heuristic + hook:** `backend/evaluation/scoring/ragas_metrics.py:85-199` tính `context_precision`, `context_recall`, `faithfulness` (dựa trên overlap token ≥ 0.45), `answer_relevancy` hoàn toàn bằng heuristic từ `_content_tokens`; hàm `evaluate_ragas_sample` nhận `llm_judge` callable nhưng không có implementation LLM judge nào trong repo; `ragas` không có trong `backend/requirements.txt`.
- **Offline baseline không chạy RAG pipeline thật:** `backend/evaluation/runner/baseline_eval.py:40-56` tự viết `_offline_retrieve` (so khớp token trên 3 file `.md`) và `_offline_answer` (copy nguyên nội dung doc đầu tiên). Báo cáo `backend/evaluation/results/phase1_baseline.md:1-37` ghi nhận `Mode: offline`, `p50 Latency: 0.14 ms` — đây không phải số liệu của Advanced RAG thật.
- **Golden sets hạn hẹp & live runs đã cũ:** `backend/evaluation/datasets/golden_set.json` chỉ có 9 cases (7 in-doc, 2 out-of-doc); `history_golden_set.json` chỉ có 5 cases. Kết quả live gần nhất (`m05_qdrant_eval.json`, `p5_history_eval.json`) chạy từ `2026-10-12` (trước Hybrid Search, Reranker, Corrective RAG, Agentic Mode, Excel SQL).
- **Corrective RAG chưa nối LLM/Web/EvidenceEvaluator:**
  - `backend/app/chat/pipeline.py:202-204`: `CorrectiveRagRunner(max_retries=settings.corrective_max_retries)` không truyền `grader` (nên bỏ qua `settings.corrective_grader_model`), không truyền `corrector`, không truyền `web_search_provider` (bỏ qua `settings.web_search_fallback_enabled` và `infrastructure/web_search.py`).
  - `backend/app/chat/corrective.py:293-376`: `EvidenceEvaluator` chỉ được gọi trong `test_corrective_rag.py`, không xuất hiện trong `pipeline.py`, `orchestrator.py` hay `routes/chat.py`.
- **Agentic Mode bugs khi chạy production:**
  - `backend/app/chat/orchestrator.py:140` khai báo `active_version_ids: tuple[str, ...] = ()` nhưng `orchestrator.py:536-550` không nạp `active_version_ids` cho nhánh `AGENTIC`. Tại `orchestrator.py:675-680` truyền `active_version_ids=plan.active_version_ids` (`()`) vào `create_rag_search_handler` → `QdrantActiveVersionRetriever._get_relevant_documents` (`retriever.py:42-44`) gặp `if not version_ids: return []` → **mọi lệnh `rag_search` trong Agentic Mode thật luôn trả 0 kết quả**.
  - `backend/app/chat/orchestrator.py:487` đọc `session_scope = getattr(loaded, "retrieval_scope", None)`, trong khi `LoadedHistory` (`backend/app/conversations/history.py:48-50`) định nghĩa property `.scope` (không có `.retrieval_scope`) → **`session_scope` luôn là `None`**, vô hiệu hóa `SELECTED_DOCUMENTS` cho `run_sql`.
  - `backend/app/chat/orchestrator.py:517` gọi `agent_tool_schemas(include_run_sql=include_run_sql)` mặc định bật `include_excel_query=True` (`agent_tools.py:74`), quảng bá tool `query_excel_table` cho LLM, nhưng `orchestrator.py:681-685` chỉ đăng ký `excel_handler` khi `self.excel_loader_fn is not None` — `routes/chat.py` không bao giờ truyền `excel_loader_fn`.
  - `backend/app/chat/orchestrator.py:783-809` (`stream_final` nhánh `AGENTIC`) chờ chạy xong toàn bộ `AgenticRunner` rồi mới `yield ProviderStreamChunk(answer, None)` một lần duy nhất (buffered, không stream từng token).

### 3.2 Bằng chứng Giai đoạn 2 — Reliability & Security
- **Privilege Escalation trên `/auth/register`:** `backend/app/api/routes/auth.py:26-29, 58-70` nhận trực tiếp `roles: list[UserRole]` từ body public mà không kiểm tra quyền người gọi → bất kỳ ai đều có thể đăng ký tài khoản `["admin"]`.
- **Auth gaps & thiếu DB index:**
  - `backend/app/shared/config.py:124`: `jwt_secret_key` mặc định là `"dev-insecure-secret-change-in-production"`, không có `@model_validator` từ chối khởi động khi `auth_enabled=True` với secret mặc định.
  - `backend/app/api/routes/auth.py:73-86, 109-127, 130-150`: không truyền `tenant_id` khi tạo token; `/auth/refresh` không kiểm tra `is_active` trong MongoDB.
  - `backend/app/documents/indexes.py` và `backend/app/conversations/indexes.py`: không khởi tạo unique index cho `users.username`.
- **Endpoints không được bảo vệ & IDOR:**
  - `backend/app/api/dependencies/auth.py:54`: `require_roles` không được import hay dùng ở bất kỳ route nào.
  - `backend/app/api/routes/documents.py`: `GET /documents` (line 249), `GET /{doc}/versions/{ver}/preview` (line 181), `PUT /{doc}` (line 305), `POST /{doc}/re-index` (line 339) đều **không có** `Depends(get_current_user)` và không kiểm tra `can_access_resource`.
  - `backend/app/api/routes/sessions.py`: `POST /sessions` (line 97) không gắn `user_id` từ `current_user`; `GET /sessions` (line 113) không lọc theo user/role.
  - `backend/app/api/routes/chat.py:431-509, 566-623`: không kiểm tra `can_access_resource` cho `payload.session_id` và `payload.attachments`.
  - `backend/app/shared/auth.py:214-215`: `if not allowed_roles: return True` — nếu tài liệu có `owner_id="userA"` và `allowed_roles=[]` (mặc định khi upload), `userB` vẫn vượt qua `can_access_resource` vì `not allowed_roles` trả `True`!
- **Access-aware Retrieval bị đứt mạch:**
  - `backend/app/rag/indexing.py:44-74`: `build_vector_records` không nhận và không gán `owner_id`/`allowed_roles` vào `VectorRecord`.
  - `backend/app/rag/retriever.py:46`: `filters = VectorFilter(version_ids=version_ids)` không truyền `owner_id`/`allowed_roles`.
  - `backend/app/infrastructure/qdrant_vector_index.py:124`: `ensure_collection` chỉ tạo keyword payload index cho `document_id`, `version_id`, `file_name` (không tạo cho `owner_id`, `allowed_roles`).
- **Semantic Cache chưa wire vào chat:** Grep toàn bộ `backend/app/` cho thấy `semantic_cache` chỉ xuất hiện ở `main.py:29` (khởi tạo), `routes/documents.py:37-42` (invalidate), và `workers/ingestion_worker.py:30, 61-65` (invalidate). Không có lời gọi `.get()` hoặc `.set()` nào trong `routes/chat.py`, `chat/pipeline.py`, hay `chat/orchestrator.py`.
- **Health endpoint race condition:** `backend/app/main.py:76-78` gọi `app.state.cloud_connections.connect_all()`, dẫn tới `MongoDBConnection.connect()` (`mongo.py:43`) và `QdrantConnection.connect()` (`qdrant.py:36`) gọi `self.close()` trên client dùng chung trong lúc các request khác đang thực thi.
- **Unbounded file upload:** `backend/app/api/routes/documents.py:169` chỉ giới hạn `MAX_XLSX_BYTES + 1` (10 MiB) cho `.xlsx`; các file `.pdf`, `.txt`, `.md` gọi `await file.read()` không giới hạn.
- **Excel SQL security (điểm mạnh đã có test):** `backend/app/documents/excel/sql_guard.py:200-450`, `backend/app/infrastructure/duckdb_executor.py:141-336`, `backend/tests/unit/test_sql_guard.py`, `test_duckdb_executor.py`, `backend/tests/integration/test_run_sql_rbac.py` đều PASS trong bộ CI defaults.
- **Unpinned / Plain secrets / Hardcoded CORS:** `backend/app/shared/config.py:35` (`embedding_api_key: str`), `backend/app/main.py:54` (`allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"]`), `backend/app/rag/llm.py:20` & `embeddings.py:33` không có timeout/retry/circuit-breaker tường minh.

### 3.3 Bằng chứng Giai đoạn 3 — Observability
- **Langfuse thiếu dependency và wire không đầy đủ:**
  - `backend/requirements.txt` (27 dòng) không có `langfuse` → `get_tracer()` (`infrastructure/observability.py:204-206`) luôn fallback về `NoOpTracer` trong môi trường cài sạch từ `requirements.txt`.
  - `backend/app/api/routes/chat.py:449, 462, 494, 605` không truyền `request.app.state.tracer` cho stateless `_answer_with_tools`, non-tool `answer_question`, và non-tool `prepare_rag_stream`.
  - `backend/app/chat/pipeline.py:153-156` tạo `active_trace = ...` mà không dùng `with active_trace:`, nên `LangfuseTrace.__exit__` (`sdk_trace.update`) không bao giờ được gọi ở `pipeline.py`.
- **SSE status events không được phát ra:** `ChatStatusEvent` (`chat/events.py:17`), `SSEStatusEvent` (`api/streaming/sse_schema.py`), `status_frame` (`api/streaming/event_adapter.py`) không được import trong `backend/app/api/routes/chat.py`; `orchestrator.py:714-721` không truyền `on_status` vào `AgenticRunner.run()`.
- **Thiếu Structured Logging / Request ID / Metrics:** Grep toàn bộ `backend/app/` cho `logging.getLogger|basicConfig|structlog|prometheus|opentelemetry|X-Request-ID|correlation` chỉ trả về 6 lời gọi `logging.getLogger(__name__)` và 1 logger `app.chat_stream.metrics` (`stream_metrics.py:11`), không có formatter, middleware hay `/metrics`.

### 3.4 Bằng chứng Giai đoạn 4 — Deployment & Testing
- **Test Isolation Defect (đã tái hiện và chứng minh):**
  - Chạy `tests/unit` với `.env` local → 31 failures, 9 errors (40/332). Chạy lại cùng lệnh với CI default env flags → **332/332 PASS** trong `3.615s`.
  - Chạy `tests/integration` với `.env` local → 58 failures, 13 errors (71/181). Chạy lại cùng lệnh với CI default env flags → **181/181 PASS** trong `13.586s`.
- **16 legacy smoke scripts bị bỏ qua:** `backend/tests/integration/` chứa 20 file `test_*.py` (chạy trong CI) và 16 file `smoke_*.py` (không chạy trong `unittest discover` hay `.github/workflows/backend-ci.yml`).
- **Docker & Compose gaps:**
  - `backend/Dockerfile:1-22`: single-stage, giữ `build-essential`, không tạo non-root `USER`, không có `HEALTHCHECK`.
  - `frontend/Dockerfile:14-25`: copy nguyên `node_modules` (gồm Playwright, TypeScript, ESLint) vào `runner`, chạy root, không dùng `output: "standalone"` trong `frontend/next.config.ts`.
  - `docker-compose.yml:1-75`: thiếu service ARQ worker (`app.workers.ingestion_worker.WorkerSettings`); `qdrant` dùng `qdrant/qdrant:latest`; không có `restart` policy; ngoài ra `config.py:286` bắt buộc `QDRANT_URL` phải dùng `https://`, mâu thuẫn với service `qdrant` HTTP local trong `docker-compose.yml`.
- **CI Workflow gaps:** `.github/workflows/backend-ci.yml` và `frontend-ci.yml` không build Docker image, không chạy Playwright E2E (`frontend/e2e/`), không chạy security audit (`pip-audit`/`npm audit`), và chỉ test duy nhất cấu hình `.env.example` (tất cả flags=`false`).
- **E2E coverage gap:** Grep `/hr` trên toàn bộ 8 file `frontend/e2e/*.spec.mts` trả về 0 kết quả.

### 3.5 Bằng chứng Giai đoạn 5 — Documentation & Demo
- **README lệch mạnh với mã nguồn:**
  - `README.md:5, 153, 155`: ghi "Single-user RAG MVP", "Authentication/RBAC and multi-tenancy are deferred", "251 unit tests", "210 Node tests"; không đề cập Docker Compose, S3, DuckDB/Excel SQL, Agentic Mode, Corrective RAG, ARQ Worker, Langfuse hay HR Portal (`/hr`).
  - `backend/README.md:158, 192`: vẫn ghi `TOOL_USE_ENABLED` là JSON-only và `STORAGE_BACKEND` "Currently only supports local"; thiếu bảng endpoint `/auth/*`, `PATCH /sessions/{session_id}/scope`, và toàn bộ biến môi trường Phase 2–5 & Excel SQL.
  - `frontend/README.md:70, 177`: ghi "custom scope selection UI is not implemented" dù `DocumentScopeSelector` đã được gắn tại `frontend/components/chat/chat-preview.tsx:129`; vẫn ghi 210 Node tests thay vì 237.
- **Demo & UI gaps:**
  - `frontend/` không có bất kỳ tham chiếu nào đến `/auth/login`, `/auth/register`, hay `Authorization`/`Bearer` header.
  - `docs/frontend-demo-readiness.md:56-62` ghi nhận rõ các release gate còn mở (9 high npm advisories lịch sử chưa audit lại, chưa có manual a11y sign-off, chưa có inline PDF viewer).

---

## 4. Các vấn đề, thiếu sót và rủi ro cần xử lý

### 4.1 Critical (Blocker — cần xử lý ngay trước khi bật tính năng hoặc deploy)
1. **Lỗ hổng Leo thang đặc quyền & IDOR khi bật `AUTH_ENABLED=true`:**
   - `POST /auth/register` cho phép tự gán role `admin`; nhiều route `/documents/*`, `/sessions/*`, `/chat*` thiếu auth/ownership check; `can_access_resource` cho phép truy cập mọi resource khi `allowed_roles=[]`; Qdrant vector retrieval không lọc theo RBAC; `JWT_SECRET_KEY` mặc định yếu không bị chặn lúc startup.
2. **Agentic Mode bị hỏng trong production (`orchestrator.py`):**
   - `rag_search` luôn trả 0 chunks vì `PreparedChatAnswer.active_version_ids` là `()`; `session_scope` luôn `None` do gọi sai tên thuộc tính `.retrieval_scope` (đúng là `.scope`); `query_excel_table` được quảng bá schema nhưng không có handler trong `routes/chat.py`.
3. **Race condition hủy connection pool trong `GET /health/dependencies` (`main.py:78`):**
   - Mỗi lần gọi `/health/dependencies` sẽ đóng (`self.close()`) và khởi tạo lại shared `MongoClient`/`QdrantClient`, gây đứt gãy các request đồng thời dưới tải thực tế.
4. **Uncommitted bugfix trong working tree (`sql_service.py`):**
   - Bản commit HEAD `31f2bf8` đang bị `ImportError` (`DocumentRepository` không tồn tại) trong `create_excel_sql_service()`; bản sửa cục bộ sang `MongoDocumentRepository` chưa được commit.

### 4.2 High (Rủi ro vận hành, độ chính xác & khả năng kiểm chứng)
5. **111 Backend tests bị fail khi local `.env` bật feature flags:**
   - Thiếu test config isolation (chưa reset/patch `settings` hoặc dùng `Settings` độc lập), gây false-negative liên tục khi dev làm việc với cấu hình thực tế.
6. **Tính năng đánh dấu hoàn thành nhưng chưa nối dây (Half-wired features):**
   - `SemanticCache` không bao giờ được đọc/ghi trong chat; `CorrectiveRagRunner` không nối LLM grader, `TavilyWebSearchProvider`, và `EvidenceEvaluator`; `LangfuseTracer` thiếu package `langfuse` trong `requirements.txt`, thiếu wiring ở non-tool/stateless paths, và `pipeline.py` không đóng trace context; `SSEStatusEvent` chưa phát ra từ `routes/chat.py`.
7. **Nguy cơ DoS từ Upload file không giới hạn dung lượng:**
   - `.pdf`, `.txt`, `.md` đọc toàn bộ vào RAM qua `await file.read()` không kiểm tra max bytes; `/auth/*` và `/documents/upload` không có rate limit.
8. **Chưa có Eval thực tế cho Advanced RAG, Corrective RAG, Agentic Mode & Excel SQL:**
   - `baseline_eval.py` hiện tại chỉ chạy mock keyword retrieval nên không dùng được làm baseline khoa học; chưa có LLM-judge/RAGAS thật và chưa có Agent/SQL evaluation dataset.

### 4.3 Medium (Vận hành, Observability, Deployment & Docs)
9. **Observability thiếu nền tảng production:** Không có structured JSON logging, không có `X-Request-ID` middleware xuyên suốt, không có Prometheus `/metrics` hay OpenTelemetry.
10. **Container & Deployment chưa production-ready:** CORS hardcode localhost; Dockerfile chạy root, single-stage BE, FE copy devDependencies; `docker-compose.yml` thiếu ARQ worker, dùng `qdrant:latest`, và `QDRANT_URL` validator không tương thích Qdrant HTTP trong `local-infra`; chưa có reverse proxy SSE config.
11. **Tài liệu lỗi thời & E2E bỏ sót surface mới:** `README.md`, `backend/README.md`, `frontend/README.md` chưa phản ánh kiến trúc hiện tại; không có Playwright E2E cho `/hr/*` và `DocumentScopeSelector`; Frontend chưa hỗ trợ Auth UI.

### 4.4 Ghi nhận về Backend Structural Refactoring *(Chỉ ghi nhận, không thực hiện)*
Các vấn đề ranh giới kiến trúc nội bộ phát hiện trong quá trình audit:
1. **Deferred imports lách luật AST (`tests/architecture/test_dependency_rules.py:25-41`):**
   - Bộ test kiến trúc chỉ kiểm tra `tree.body` (module-level imports), bỏ qua các import nằm bên trong thân hàm:
     - `backend/app/rag/retriever.py:110, 119` import trực tiếp `app.infrastructure.qdrant_vector_index.QdrantVectorIndex` và `app.documents.repository.MongoDocumentRepository` (vi phạm nguyên tắc `rag -> shared` only).
     - `backend/app/conversations/service.py:53` import `app.chat.citation_mapping.map_verified_citations` (vi phạm nguyên tắc một chiều `chat -> conversations`, tạo phụ thuộc ngược `conversations -> chat`).
     - `backend/app/documents/ingestion.py:692, 699`, `backend/app/documents/service.py:182, 189`, và `backend/app/documents/excel/sql_service.py:848` import trực tiếp `app.infrastructure.*` bên trong factory functions thay vì lắp ráp tại Composition Root (`main.py` hoặc module `composition/` riêng).
2. **Thiếu Composition Root tập trung:**
   - Các service (`DocumentService`, `ConversationService`, `ExcelSqlService`, `ChatOrchestrator`) đang tự tạo hoặc gọi lazy factory rải rác trong `routes/` và `chat/orchestrator.py` (ví dụ `app.state.excel_sql_service` được đọc ở `chat.py:382` nhưng không bao giờ được khởi tạo ở `main.py`). Cần gom việc khởi tạo adapter/port về Composition Root khi thực hiện refactoring (nếu được phê duyệt sau audit).
3. **Global mutable `settings` singleton:**
   - Nhiều module import trực tiếp `from app.shared.config import settings` thay vì inject `Settings`, gây rò rỉ cấu hình `.env` sang 111 backend tests và khó chạy ma trận đánh giá đa cấu hình (Config A/B/C) trong cùng tiến trình.

---

## 5. Những hạng mục đã hoàn thiện, không cần làm lại

Các thành phần dưới đây đã được kiểm chứng có mã nguồn sạch, thiết kế tốt và pass kiểm thử đầy đủ — chỉ cần giữ nguyên và bảo vệ bằng regression test:

1. **Hexagonal Architecture & Core Domain Models:** Phân tầng `api/`, `chat/`, `conversations/`, `documents/`, `rag/`, `tool_use/`, `infrastructure/`, `shared/` (chỉ cần xử lý các deferred imports ở mục 4.4 nếu quyết định refactor).
2. **Immutable Document Lifecycle & Safe XLSX Validation:**
   - Versioning bất biến (`PENDING → PROCESSING → INDEXED/FAILED`), giữ active version cũ khi version mới fail, soft-delete + cleanup pending, `StorageBackend` Local & S3 (`IfNoneMatch`, rollback khi Mongo lỗi).
   - `documents/excel/validation.py` (giới hạn 10 MiB, 64 MiB expanded, zip-bomb, chặn macro, công thức literal) và `documents/excel/tabular.py` (chuẩn hóa Parquet + selective text-only embedding + 0-chunk workbook support).
3. **Excel SQL Sandbox & AST Guard (`sql_guard.py`, `duckdb_executor.py`, `sql_service.py`):**
   - `sqlglot` DuckDB AST whitelist, chặn DDL/DML/TVF/system functions, tự động ép `LIMIT <= max_rows`, DuckDB `lock_configuration=true` + `disabled_filesystems='LocalFileSystem'` + watchdog `conn.interrupt()` + tách credential S3 ingest/query + structured SQL audit log.
4. **Conversation Persistence, Atomic Turn Guard & History-aware Context Budgeting:**
   - Khóa generation 1 lượt/session (`409 Conflict`), paired `COMPLETED` turns, `ContextBudgetBuilder` (5 vùng phân bổ token), `QueryRewriter` (gating câu hỏi độc lập + lexical grounding).
5. **Typed SSE Wire Protocol & JSON/SSE Terminal Parity:**
   - `sse_schema.py`, `event_adapter.py`, `stream_metrics.py`, `frontend/lib/sse/parser.ts` (UTF-8 chunk splitting, strict sequence/order validation, terminal `COMPLETED`/`PARTIAL`/`FAILED` parity).
6. **Frontend Core Architecture, Contract Parity & HR Demo Portal UI:**
   - `npm.cmd run test:contract` (63 schemas), `typecheck`, `lint`, 237/237 Node unit tests; tách biệt sạch `app/(workspace)/` và `app/hr/` với `DocumentScopeSelector`, `CitationContent`, `HrChatbotWidget`, `ui_context`/`dashboard_snapshot` và Guided Tour.

---

## 6. Đề xuất thứ tự ưu tiên triển khai

Để tránh đánh giá sai trên hệ thống đang lỗi hoặc triển khai hạ tầng khi bảo mật chưa kín, đề xuất lộ trình thực thi theo thứ tự phụ thuộc kỹ thuật sau:

### Bước 0 (Tiền điều kiện — Pre-Stage Stabilization, 1–2 ngày)
- Chốt commit bản sửa `sql_service.py` (`MongoDocumentRepository`) và `.githooks/*` đang nằm ở working tree.
- Khắc phục **test config isolation** để 100% Backend unit/integration tests pass độc lập với `.env` local.
- Sửa 3 lỗi nối dây cốt lõi của **Agentic Mode** (`active_version_ids`, `loaded.scope`, `query_excel_table` schema/handler parity) và bổ sung wiring cho **Corrective RAG** (`grader_model`, `TavilyWebSearchProvider`, `EvidenceEvaluator`) để hệ thống chạy đúng trước khi đo đạc.

### Bước 1 — Giai đoạn 2 (Reliability & Security) *(Ưu tiên cao nhất cho an toàn hệ thống)*
- Sửa race condition ở `/health/dependencies` (dùng `ping`/non-destructive check thay vì `connect_all()` đóng shared pool; mở rộng check Redis/S3).
- Vá toàn bộ lỗ hổng **Auth/RBAC/IDOR**: khóa role self-assignment ở `/auth/register`, chặn `JWT_SECRET_KEY` mặc định khi `AUTH_ENABLED=true`, thêm unique index `users.username`, gắn `get_current_user`/`require_roles`/`can_access_resource` cho toàn bộ `/documents/*`, `/sessions/*`, `/chat*`, sửa logic `allowed_roles=[]` trong `can_access_resource`, và nối Access-aware Retrieval vào `build_vector_records` + `retriever.py` + Qdrant payload indexes.
- Wire hoàn chỉnh `SemanticCache` (`get`/`set`) vào luồng chat kèm phân vùng RBAC + version snapshot; thêm rate limit cho `/auth/*` và `/documents/upload`; bổ sung giới hạn byte tối đa cho upload `.pdf`/`.txt`/`.md`; cấu hình timeout/retry/circuit breaker cho LLM & Embeddings; chuyển `embedding_api_key` sang `SecretStr` và cấu hình CORS từ env + HTTP security headers.

### Bước 2 — Giai đoạn 3 (Observability) *(Nền tảng để đo lường ở bước Evaluation)*
- Chuẩn hóa structured JSON logging và HTTP middleware `X-Request-ID` xuyên suốt mọi routes/logs/traces.
- Thêm `langfuse` vào `backend/requirements.txt` (hoặc optional extra rõ ràng), truyền `tracer` đồng nhất qua tất cả luồng JSON/SSE (tool, non-tool, stateless, persistent), sửa `with active_trace:` trong `pipeline.py`, và phát `SSEStatusEvent` (`status` frame) cho Corrective/Agentic steps.
- Bổ sung metrics chuẩn hóa (`/metrics` Prometheus hoặc OpenTelemetry) cho HTTP latency, RAG stage latency, TTFT, token/cost, cache hit ratio, và error rate.

### Bước 3 — Giai đoạn 1 (RAG & Agent Evaluation) *(Đo đạc chính xác sau khi pipeline + tracing đã chuẩn)*
- Mở rộng Golden Datasets (HR policies, PDF đa trang, multi-turn history, Excel SQL `run_sql`, multi-step Agentic, out-of-domain/refusal, prompt injection).
- Nâng cấp `backend/evaluation/` với LLM-as-a-Judge / RAGAS chuẩn thực tế + **Agent & SQL Trajectory Evaluator** (tool selection accuracy, SQL execution match, citation accuracy, latency p50/p95/TTFT, token & estimated cost).
- Chạy **Benchmark Matrix** so sánh định lượng Config A (Advanced RAG) vs Config B (Corrective RAG) vs Config C (Agentic + Excel SQL + Semantic Cache) trên `rag_documents_eval` và xuất `docs/evaluation/FINAL-EVALUATION-REPORT.md`.

### Bước 4 — Giai đoạn 4 (Deployment & Testing)
- Hardening `backend/Dockerfile` (multi-stage, non-root user, `HEALTHCHECK`), `frontend/Dockerfile` (Next.js `output: "standalone"`, non-root user), `docker-compose.yml` (thêm ARQ worker, pin `qdrant` tag, `restart` policy, cho phép HTTP Qdrant ở local profile) và bổ sung `docker-compose.prod.yml` + cấu hình Nginx/Reverse Proxy tắt SSE buffering.
- Mở rộng CI (`.github/workflows/`): thêm Docker build check, Playwright E2E (bổ sung specs cho `/hr/*` và `DocumentScopeSelector`), feature-flag matrix test, và dependency security audit (`pip-audit`/`npm audit`); dọn dẹp hoặc tích hợp 16 file `smoke_*.py` cũ.

### Bước 5 — Giai đoạn 5 (Documentation & Demo)
- Đồng bộ lại toàn bộ `README.md`, `backend/README.md`, `frontend/README.md`, `docs/README.md` và `task/Task.md` phản ánh đúng kiến trúc, tính năng, số lượng test, biến môi trường và kết quả Benchmark Matrix.
- Hoàn thiện kịch bản Demo end-to-end (cập nhật `qa-mock-api.mjs` & `demo-smoke.mjs` bao phủ HR Portal + Excel SQL, script seed dữ liệu mẫu, runbook trình diễn kèm giải pháp cho Frontend Auth UI / Inline PDF Viewer nếu nằm trong phạm vi chốt).
