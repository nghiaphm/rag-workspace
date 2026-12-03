# Reproducible evaluation and test-counting targets for rag-workspace.
# On Windows without GNU Make, invoke `.\.venv\Scripts\python.exe eval/run_all.py <flags>` directly.

PYTHON ?= python
DATASET ?= v1
EVAL_COLLECTION ?= rag_documents_eval
BM25_COLLECTION ?= rag_documents_eval_bm25
SPARSE_BACKEND ?= legacy_match_text
RETRIEVAL_MODE ?= dense
JUDGE_MODEL ?= gemini-3.5-flash-lite

.PHONY: count-tests eval-validate eval-index-bm25 eval-retrieval eval-retrieval-v2 eval-answer eval-answer-v2 eval-latency eval-latency-v2 eval-text2sql eval-security eval-quick eval-all

count-tests:
	$(PYTHON) scripts/count_tests.py

eval-validate:
	$(PYTHON) eval/run_all.py --validate

eval-index-bm25:
	$(PYTHON) eval/index_bm25_collection.py --recreate

eval-retrieval:
	$(PYTHON) eval/run_all.py --retrieval --dataset $(DATASET) --collection $(EVAL_COLLECTION) --sparse-backend $(SPARSE_BACKEND)

eval-retrieval-v2:
	$(PYTHON) eval/run_all.py --retrieval --dataset v2 --collection $(BM25_COLLECTION) --sparse-backend qdrant_bm25 --include-multilingual-rerank

eval-answer:
	$(PYTHON) eval/run_all.py --answer --dataset $(DATASET) --collection $(EVAL_COLLECTION) --retrieval-mode $(RETRIEVAL_MODE) --sparse-backend $(SPARSE_BACKEND) --judge-model $(JUDGE_MODEL)

eval-answer-v2:
	$(PYTHON) eval/run_all.py --answer --dataset v2 --collection $(BM25_COLLECTION) --retrieval-mode hybrid --sparse-backend qdrant_bm25 --judge-model $(JUDGE_MODEL)

eval-latency:
	$(PYTHON) eval/run_all.py --latency --dataset $(DATASET) --collection $(EVAL_COLLECTION) --retrieval-mode $(RETRIEVAL_MODE) --sparse-backend $(SPARSE_BACKEND)

eval-latency-v2:
	$(PYTHON) eval/run_all.py --latency --dataset v2 --collection $(BM25_COLLECTION) --retrieval-mode hybrid --sparse-backend qdrant_bm25

eval-security:
	$(PYTHON) eval/run_all.py --security

eval-text2sql:
	$(PYTHON) eval/run_all.py --text2sql

eval-quick:
	$(PYTHON) eval/run_all.py --quick

eval-all:
	$(PYTHON) eval/run_all.py --all --dataset $(DATASET) --collection $(EVAL_COLLECTION) --retrieval-mode $(RETRIEVAL_MODE) --sparse-backend $(SPARSE_BACKEND) --judge-model $(JUDGE_MODEL)
