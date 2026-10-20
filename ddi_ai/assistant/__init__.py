"""Platform Assistant backend (Req 24-27).

* :mod:`ddi_ai.assistant.kb` - Knowledge_Base loader: operator markdown in
  ``knowledge_base/*.md`` plus generated ``plan:<id>`` and ``legal:<type>``
  entries, indexed into ``documents`` (``source_type='kb'``) through
  :mod:`ddi_ai.rag`.
* :mod:`ddi_ai.assistant.context` - per-message LLM context: top-k current KB
  passages plus, for a valid Session only, the caller's own ``AccountSummary``.
* :mod:`ddi_ai.assistant.response` - Assistant_Response model, ``parse`` (raises
  only ``ResponseParseError``) and canonical JSON printer.
"""
