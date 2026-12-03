# Latency Benchmark Report (`POST /chat/stream` SSE)

- **Generated (UTC)**: `2026-12-03T09:45:39.356168+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Dataset**: `eval/golden_set_v2.jsonl` (`n=36/36` OK, `3` warm-up queries discarded, `0` retried)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Models**: LLM=`openai/gpt-oss-120b` | Embedding=`gemini-embedding-001` | Reranker=`none (PassThrough)`
- **Cache**: `semantic_cache_enabled=False`
- **Machine**: `Windows-11-10.0.26300-SP0` | CPU=`Intel64 Family 6 Model 154 Stepping 3, GenuineIntel` (16 cores) | RAM=`15.68 GB` | Python=`3.12.10`
- **Network**: Local HTTP/1.1 SSE client -> local Uvicorn (127.0.0.1) -> Qdrant (78fd5995-f6b1-4815-a0cd-6783c33eb051.us-east-2-0.aws.cloud.qdrant.io, collection=rag_documents_eval_bm25), Google Gemini Embeddings (gemini-embedding-001), Groq Cloud LLM (openai/gpt-oss-120b); in-memory eval manifest for active_version_ids.

## Per-Stage & End-to-End Latency Breakdown (ms)

| Stage | n | p50 (ms) | p95 (ms) | Mean (ms) | Max (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Query Rewrite (server) | 36 | 0.03 | 0.05 | 0.04 | 0.36 |
| Retrieval — Embed + Qdrant (server) | 36 | 1407.74 | 2291.26 | 1549.41 | 2450.03 |
| Rerank (server) | 36 | 0.34 | 1.17 | 0.46 | 1.73 |
| LLM TTFT (`start` -> first `delta`) | 36 | 1099.35 | 5198.58 | 1860.28 | 6117.58 |
| LLM Generation Total (server) | 36 | 1421.5 | 5222.11 | 2053.71 | 6138.82 |
| **Client SSE TTFT (`submit` -> first `delta`)** | 36 | 2638.32 | 6772.51 | 3425.88 | 7475.25 |
| **Client SSE End-to-End (`submit` -> `done`)** | 36 | 2958.8 | 6821.15 | 3616.54 | 7493.9 |
