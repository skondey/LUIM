"""Research and retrieval (RAG) backed by pgvector (task 23; Req 4.7).

* :mod:`ddi_ai.rag.chunker` - token-aware chunking, content hashes, embedders.
* :mod:`ddi_ai.rag.store` - ``RAGStore`` (pgvector / in-memory), filters, reranking.
* :mod:`ddi_ai.rag.retriever` - ``VectorResearchRetriever``, ``index_research``,
  ``make_research_retriever`` (lexical fallback).
"""
