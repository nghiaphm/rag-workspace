# Test & Verification Counting (`rag-workspace`)

This document defines the three mutually exclusive verification buckets for `rag-workspace` and provides reproducible commands to collect counts directly from the codebase.

---

## 1. Live Non-Overlapping Counts

Generated directly by [scripts/count_tests.py](../scripts/count_tests.py):

| Bucket | Sub-suite | Command / Source | Count |
| :--- | :--- | :--- | ---: |
| **1. Behavioral Tests** | Backend Unit | `python -m unittest discover -s tests/unit -v` (inside `backend/`) | 368 |
| **1. Behavioral Tests** | Backend Offline Integration | `python -m unittest discover -s tests/integration -v` (inside `backend/`) | 186 |
| **1. Behavioral Tests** | Frontend Node Unit | `node --test tests/*.test.mjs` (`29` files inside `frontend/`) | 238 |
| *Subtotal (Unit + Integration)* | | | *792* |
| **1. Behavioral Tests** | Frontend Playwright E2E | `npx playwright test --list` (`10` `.spec.mts` files inside `frontend/`) | 71 |
| **Bucket 1 Total (Behavioral)** | | | **863** |
| **2. Architecture Checks** | Backend AST Dependency Rules | `python -m unittest discover -s tests/architecture -v` (inside `backend/`) | **9** |
| **3. Contract Checks** | OpenAPI / SSE TypeScript Parity | `node tests/verify-api-contract.mjs` (inside `frontend/`) | **64** |
| **Total (Behavioral + Architecture Tests)** | | | **872** |
| **Total (All 3 Non-Overlapping Buckets)** | | | **936** |

---

## 2. Non-Overlap Verification

- **Backend suites (`363 + 186 + 9`)**: Isolated into disjoint directories (`backend/tests/unit`, `backend/tests/integration`, `backend/tests/architecture`). Manual smoke scripts live separately in `backend/tests/smoke/` and are excluded from all counts above.
- **Frontend Node unit (`238`) vs. OpenAPI contract checks (`64`)**: `npm run test` executes `node --test tests/*.test.mjs`, whereas `npm run test:contract` executes the standalone TypeScript compiler check `node tests/verify-api-contract.mjs`. Because `verify-api-contract.mjs` does not end in `.test.mjs`, there is **zero overlap** between the `238` Node unit tests and the `64` OpenAPI/SSE schema validations.
- **Playwright E2E (`71`)**: Lives exclusively under `frontend/e2e/*.spec.mts` and executes against the standalone Next.js build (`frontend/scripts/run-e2e.mjs`).

---

## 3. Reproducible Collection Commands

Run from the repository root:

```powershell
# Markdown table output
.\.venv\Scripts\python.exe scripts/count_tests.py

# Machine-readable JSON output
.\.venv\Scripts\python.exe scripts/count_tests.py --json
```

---

## 4. Recommended CV Wording

Use one of these two exact, interview-defensible phrasings:

- **Detailed (all 3 buckets)**:
  > *"Covered by **858** behavioral tests (**787** unit/integration, **71** Playwright E2E), **9** AST architecture checks, and **64** OpenAPI/SSE contract validations (**931** non-overlapping checks total)."*
- **Compact (`867+`)**:
  > *"Covered by **867+** automated tests (**787** unit/integration, **71** Playwright E2E, **9** AST architecture checks) plus **64** OpenAPI/SSE contract schema validations."*
