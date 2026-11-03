"""Platform Assistant backend (Req 24-27).

* :mod:`ddi_ai.assistant.kb` - Knowledge_Base loader: operator markdown in
  ``knowledge_base/*.md`` plus generated ``plan:<id>`` and ``legal:<type>``
  entries, indexed into ``documents`` (``source_type='kb'``) through
  :mod:`ddi_ai.rag`.
* :mod:`ddi_ai.assistant.context` - per-message LLM context: top-k current KB
  passages plus, for a valid Session only, the caller's own ``AccountSummary``.
* :mod:`ddi_ai.assistant.response` - Assistant_Response model, ``parse`` (raises
  only ``ResponseParseError``) and canonical JSON printer.
* :mod:`ddi_ai.assistant.guard` - message length pre-check and reply
  post-filters (action allowlist and permissions, KB ids, plan facts,
  secret/PII scan, system-prompt leak filter, off-topic/unsafe decline, "don't
  know" with Support_Handoff).
* :mod:`ddi_ai.assistant.service` - per-message orchestration: checks, caps, rate
  limits, redaction, encrypted conversation log, tool-less LLM call, SSE events.
* :mod:`ddi_ai.assistant.handoff` - Support_Handoff form (transcript only with consent).
"""
