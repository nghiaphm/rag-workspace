# Evaluation Golden Set (`eval/golden_set.jsonl`)

## 1. Corpus Included

All questions in `eval/golden_set.jsonl` are grounded exclusively in the following on-disk repository files:

1. `backend/evaluation/datasets/corpus/qdrant.md` (Vietnamese — Qdrant architecture)
2. `backend/evaluation/datasets/corpus/chunking.md` (Vietnamese — text splitting defaults)
3. `backend/evaluation/datasets/corpus/llm-embedding.md` (Vietnamese — embedding model & dimensions)
4. `backend/evaluation/datasets/corpus/hr-leave-policy.md` (Vietnamese — synthetic HR leave & probation policy)
5. `backend/evaluation/datasets/corpus/security-incident-sop.txt` (Vietnamese — synthetic security SOP)
6. `data/documents/research_paper_1_ai_rag.pdf` (English — 3-page RAG architecture paper)
7. `data/documents/research_paper_2_go_microservices.pdf` (English — 3-page Go microservices paper)
8. `data/hr_employees_mock.xlsx` (Vietnamese/English — `NhanSu` sheet, 10 rows)
9. `data/prompt/enterprise_it_knowledge_base.xlsx` (English — `Knowledge Base` sheet, 50 rows `KB001`–`KB050`)
10. `eval/fixtures/versions/remote_work_policy_v2.md` superseding `eval/fixtures/versions/remote_work_policy_v1.md` (Vietnamese — synthetic `v1` -> `v2` active-version test pair)

---

## 2. Schema (`eval/golden_set.jsonl`)

Each line is one JSON object with required fields:

| Field | Type | Description |
| :--- | :--- | :--- |
| `id` | `string` | Unique identifier |
| `category` | `string` | One of: `single_doc_lookup`, `multi_doc_synthesis`, `table_excel_content`, `multilingual_diacritics`, `ambiguous_underspecified`, `out_of_scope`, `document_version` |
| `split` | `"dev" \| "test"` | Stratified split (~30% `dev` for debugging, ~70% `test` frozen for reported metrics) |
| `question` | `string` | Input user query |
| `language` | `"vi" \| "vi_no_diacritics" \| "en"` | Query language / diacritic variant |
| `gold_source_docs` | `list[dict]` | Ground-truth source file references (`doc`, optional `section`, `page_0_indexed`, `sheet`, `row`/`rows`); empty `[]` when `should_refuse=true` |
| `superseded_docs` | `list[string]` | *(Required for `document_version`)* Deprecated `v1` file path(s) that must be excluded by active-version filtering |
| `key_points` | `list[string]` | Required facts an accurate answer must cover; empty `[]` when `should_refuse=true` |
| `should_refuse` | `bool` | `true` for out-of-scope questions that must be refused without hallucination |
| `is_decoy` | `bool` | `true` for unusual/edge in-scope questions designed to catch false refusals |
| `needs_human_review` | `bool` | `true` for newly drafted questions awaiting owner review; must all be `false` before freezing `test` |
| `origin` | `string` *(optional)* | `"golden_set_v1"` for the 9 retained baseline questions |

---

## 3. Dataset Composition (54 Questions Total)

| Category | Total | `dev` (~30%) | `test` (~70%) | Decoys (`is_decoy=true`) |
| :--- | ---: | ---: | ---: | ---: |
| `single_doc_lookup` | 15 | 5 | 10 | 3 |
| `multi_doc_synthesis` | 8 | 2 | 6 | 1 |
| `table_excel_content` | 7 | 2 | 5 | 2 |
| `multilingual_diacritics` | 8 | 2 | 6 | 2 |
| `ambiguous_underspecified` | 4 | 1 | 3 | 0 |
| `out_of_scope` (`should_refuse=true`) | 8 | 3 | 5 | 0 |
| `document_version` | 4 | 1 | 3 | 1 |
| **Total** | **54** | **16 (29.6%)** | **38 (70.4%)** | **9** |

Note: The 9 retained questions from `backend/evaluation/datasets/golden_set.json` have `needs_human_review: false` (`origin: "golden_set_v1"`); all 45 newly drafted questions are marked `needs_human_review: true` pending owner review.

---

## 4. Validation Command

```powershell
# Draft validation (checks schema, category balance, and on-disk corpus files)
.\.venv\Scripts\python.exe eval/validate_golden_set.py

# Pre-freeze gate (fails if any row still has needs_human_review=true)
.\.venv\Scripts\python.exe eval/validate_golden_set.py --require-frozen
```
