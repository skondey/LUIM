"""Research and retrieval (RAG) backed by pgvector (task 23; Req 4.7).

* :mod:`luim.rag.chunker` - token-aware chunking, content hashes, embedders.
* :mod:`luim.rag.store` - ``RAGStore`` (pgvector / in-memory), filters, reranking.
* :mod:`luim.rag.retriever` - ``VectorResearchRetriever``, ``index_research``,
  ``make_research_retriever`` (lexical fallback).
"""
