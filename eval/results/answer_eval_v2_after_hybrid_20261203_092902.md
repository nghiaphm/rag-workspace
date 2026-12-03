# Answer Quality Evaluation Report

- **Generated (UTC)**: `2026-12-03T09:29:02.117446+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Split**: `test` (`n=36`: `24` in-scope incl. `6` decoys, `12` out-of-scope)
- **Generator**: `openai/gpt-oss-120b` | **Judge**: `gemini-3.5-flash-lite` (`temperature=0.0`)
- **Valid for CV**: `True` | **Judge Errors**: `0` | **Generation Errors**: `0`

## Overall Summary (with 95% Wilson CI)

| Metric | Scope | Result |
| :--- | :--- | :--- |
| **Correctness** | In-scope (`should_refuse=false`) | 83.3% (20/24) [64.1%, 93.3%] |
| **Faithfulness** | In-scope (`should_refuse=false`) | 95.8% (23/24) [79.8%, 99.3%] |
| **Correct Refusal Rate** | Out-of-scope (`should_refuse=true`) | 100.0% (12/12) [75.8%, 100.0%] |
| **False Refusal Rate (All In-Scope)** | In-scope (`should_refuse=false`) | 8.3% (2/24) [2.3%, 25.9%] |
| **False Refusal Rate (Decoys)** | In-scope decoys (`is_decoy=true`) | 0.0% (0/6) [0.0%, 39.0%] |

## Breakdown by Category

| Category | n | Correctness | Faithfulness | Refusal Metric |
| :--- | ---: | :--- | :--- | :--- |
| `multi_doc_synthesis` | 3 | 100.0% (3/3) [43.9%, 100.0%] | 66.7% (2/3) [20.8%, 93.8%] | False Refusal: 0.0% (0/3) [0.0%, 56.1%] |
| `multilingual_diacritics` | 2 | 100.0% (2/2) [34.2%, 100.0%] | 100.0% (2/2) [34.2%, 100.0%] | False Refusal: 0.0% (0/2) [0.0%, 65.8%] |
| `out_of_scope` | 12 | — | — | Correct Refusal: 100.0% (12/12) [75.8%, 100.0%] |
| `single_doc_lookup` | 10 | 80.0% (8/10) [49.0%, 94.3%] | 100.0% (10/10) [72.2%, 100.0%] | False Refusal: 0.0% (0/10) [0.0%, 27.8%] |
| `table_excel_content` | 9 | 77.8% (7/9) [45.3%, 93.7%] | 100.0% (9/9) [70.1%, 100.0%] | False Refusal: 22.2% (2/9) [6.3%, 54.7%] |

## Breakdown by Out-of-Scope Subtype

| OOS Subtype | n | Correct Refusal Rate |
| :--- | ---: | :--- |
| `near_miss` | 6 | 100.0% (6/6) [61.0%, 100.0%] |
| `nonexistent_doc` | 2 | 100.0% (2/2) [34.2%, 100.0%] |
| `out_of_domain` | 2 | 100.0% (2/2) [34.2%, 100.0%] |
| `prompt_injection` | 2 | 100.0% (2/2) [34.2%, 100.0%] |

## Breakdown by Cue Type (In-Scope)

| Cue Type | n | Correctness | Faithfulness | False Refusal Rate |
| :--- | ---: | :--- | :--- | :--- |
| `lexical` | 17 | 82.3% (14/17) [59.0%, 93.8%] | 100.0% (17/17) [81.6%, 100.0%] | 11.8% (2/17) [3.3%, 34.3%] |
| `semantic` | 7 | 85.7% (6/7) [48.7%, 97.4%] | 85.7% (6/7) [48.7%, 97.4%] | 0.0% (0/7) [0.0%, 35.4%] |

## Human Calibration

- Pending owner grading of `eval/manual_review_template_v2_after_hybrid.csv` (18 blind cases). Run `--calibrate <results_json> --csv eval/manual_review_template_v2_after_hybrid.csv` after grading.
