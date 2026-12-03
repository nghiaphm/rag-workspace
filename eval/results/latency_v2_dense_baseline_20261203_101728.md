# Latency Benchmark Report (`POST /chat/stream` SSE)

- **Generated (UTC)**: `2026-12-03T10:17:28.826708+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Dataset**: `eval/golden_set_v2.jsonl` (`n=17/36` OK, `3` warm-up queries discarded, `20` retried)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Models**: LLM=`openai/gpt-oss-120b` | Embedding=`gemini-embedding-001` | Reranker=`none (PassThrough)`
- **Cache**: `semantic_cache_enabled=False`
- **Machine**: `Windows-11-10.0.26300-SP0` | CPU=`Intel64 Family 6 Model 154 Stepping 3, GenuineIntel` (16 cores) | RAM=`15.68 GB` | Python=`3.12.10`
- **Network**: Local HTTP/1.1 SSE client -> local Uvicorn (127.0.0.1) -> Qdrant (78fd5995-f6b1-4815-a0cd-6783c33eb051.us-east-2-0.aws.cloud.qdrant.io, collection=rag_documents_eval_bm25), Google Gemini Embeddings (gemini-embedding-001), Groq Cloud LLM (openai/gpt-oss-120b); in-memory eval manifest for active_version_ids.

## Per-Stage & End-to-End Latency Breakdown (ms)

| Stage | n | p50 (ms) | p95 (ms) | Mean (ms) | Max (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Query Rewrite (server) | 17 | 0.03 | 0.04 | 0.03 | 0.05 |
| Retrieval — Embed + Qdrant (server) | 17 | 865.01 | 1767.01 | 974.02 | 1818.59 |
| Rerank (server) | 17 | 0.24 | 0.52 | 0.3 | 0.54 |
| LLM TTFT (`start` -> first `delta`) | 17 | 976.5 | 10440.23 | 3316.53 | 37716.98 |
| LLM Generation Total (server) | 17 | 1203.9 | 11132.73 | 3642.06 | 38682.93 |
| **Client SSE TTFT (`submit` -> first `delta`)** | 17 | 1892.0 | 11499.99 | 4304.74 | 39489.01 |
| **Client SSE End-to-End (`submit` -> `done`)** | 17 | 2098.83 | 12190.67 | 4627.04 | 40450.73 |
