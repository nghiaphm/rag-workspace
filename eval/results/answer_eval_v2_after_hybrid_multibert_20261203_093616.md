# Answer Quality Evaluation Report

- **Generated (UTC)**: `2026-12-03T09:36:16.260495+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Split**: `test` (`n=36`: `24` in-scope incl. `6` decoys, `12` out-of-scope)
- **Generator**: `openai/gpt-oss-120b` | **Judge**: `gemini-3.5-flash-lite` (`temperature=0.0`)
- **Valid for CV**: `True` | **Judge Errors**: `0` | **Generation Errors**: `0`

## Overall Summary (with 95% Wilson CI)

| Metric | Scope | Result |
| :--- | :--- | :--- |
| **Correctness** | In-scope (`should_refuse=false`) | 33.3% (8/24) [18.0%, 53.3%] |
| **Faithfulness** | In-scope (`should_refuse=false`) | 95.8% (23/24) [79.8%, 99.3%] |
| **Correct Refusal Rate** | Out-of-scope (`should_refuse=true`) | 100.0% (12/12) [75.8%, 100.0%] |
| **False Refusal Rate (All In-Scope)** | In-scope (`should_refuse=false`) | 66.7% (16/24) [46.7%, 82.0%] |
| **False Refusal Rate (Decoys)** | In-scope decoys (`is_decoy=true`) | 50.0% (3/6) [18.8%, 81.2%] |

## Breakdown by Category

| Category | n | Correctness | Faithfulness | Refusal Metric |
| :--- | ---: | :--- | :--- | :--- |
| `multi_doc_synthesis` | 3 | 0.0% (0/3) [0.0%, 56.1%] | 100.0% (3/3) [43.9%, 100.0%] | False Refusal: 100.0% (3/3) [43.9%, 100.0%] |
| `multilingual_diacritics` | 2 | 50.0% (1/2) [9.4%, 90.5%] | 50.0% (1/2) [9.4%, 90.5%] | False Refusal: 50.0% (1/2) [9.4%, 90.5%] |
| `out_of_scope` | 12 | — | — | Correct Refusal: 100.0% (12/12) [75.8%, 100.0%] |
| `single_doc_lookup` | 10 | 50.0% (5/10) [23.7%, 76.3%] | 100.0% (10/10) [72.2%, 100.0%] | False Refusal: 50.0% (5/10) [23.7%, 76.3%] |
| `table_excel_content` | 9 | 22.2% (2/9) [6.3%, 54.7%] | 100.0% (9/9) [70.1%, 100.0%] | False Refusal: 77.8% (7/9) [45.3%, 93.7%] |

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
| `lexical` | 17 | 47.1% (8/17) [26.2%, 69.0%] | 94.1% (16/17) [73.0%, 99.0%] | 52.9% (9/17) [31.0%, 73.8%] |
| `semantic` | 7 | 0.0% (0/7) [0.0%, 35.4%] | 100.0% (7/7) [64.6%, 100.0%] | 100.0% (7/7) [64.6%, 100.0%] |

## Human Calibration

- Pending owner grading of `eval/manual_review_template_v2_after_hybrid_multibert.csv` (18 blind cases). Run `--calibrate <results_json> --csv eval/manual_review_template_v2_after_hybrid_multibert.csv` after grading.
