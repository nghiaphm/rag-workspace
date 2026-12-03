# Latency Benchmark Report (`POST /chat/stream` SSE)

- **Generated (UTC)**: `2026-12-03T09:50:21.829549+00:00`
- **Git Commit**: `aa122bda21088b944026dd08db6c668be033537d`
- **Dataset**: `eval/golden_set_v2.jsonl` (`n=36/36` OK, `3` warm-up queries discarded, `0` retried)
- **Valid for CV**: `True` (`offline_smoke=False`)
- **Models**: LLM=`openai/gpt-oss-120b` | Embedding=`gemini-embedding-001` | Reranker=`ms-marco-TinyBERT-L-2-v2`
- **Cache**: `semantic_cache_enabled=False`
- **Machine**: `Windows-11-10.0.26300-SP0` | CPU=`Intel64 Family 6 Model 154 Stepping 3, GenuineIntel` (16 cores) | RAM=`15.68 GB` | Python=`3.12.10`
- **Network**: Local HTTP/1.1 SSE client -> local Uvicorn (127.0.0.1) -> Qdrant (78fd5995-f6b1-4815-a0cd-6783c33eb051.us-east-2-0.aws.cloud.qdrant.io, collection=rag_documents_eval_bm25), Google Gemini Embeddings (gemini-embedding-001), Groq Cloud LLM (openai/gpt-oss-120b); in-memory eval manifest for active_version_ids.

## Per-Stage & End-to-End Latency Breakdown (ms)

| Stage | n | p50 (ms) | p95 (ms) | Mean (ms) | Max (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Query Rewrite (server) | 36 | 0.03 | 0.1 | 0.05 | 0.34 |
| Retrieval — Embed + Qdrant (server) | 36 | 2217.61 | 2307.93 | 2087.7 | 2330.42 |
| Rerank (server) | 36 | 2906.9 | 3612.81 | 2811.96 | 3812.88 |
| LLM TTFT (`start` -> first `delta`) | 36 | 965.16 | 1748.69 | 1041.9 | 2147.94 |
| LLM Generation Total (server) | 36 | 1025.84 | 2075.98 | 1111.12 | 2205.61 |
| **Client SSE TTFT (`submit` -> first `delta`)** | 36 | 6261.58 | 7184.46 | 6005.65 | 7856.68 |
| **Client SSE End-to-End (`submit` -> `done`)** | 36 | 6286.88 | 7331.24 | 6073.21 | 7878.51 |
