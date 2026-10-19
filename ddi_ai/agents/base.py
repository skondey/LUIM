"""Base class for LLM sub-agents.

Each sub-agent has a name (its prompt directory), an LLM router role, and a
versioned system prompt. Every task starts from :meth:`SubAgent.new_conversation`,
a fresh message list, so no conversation state leaks between runs or agents.
The :class:`~ddi_ai.llm.client.LLMClient` (and its usage tracker) is shared.
"""

from __future__ import annotations

from typing import Any

from ddi_ai.llm.client import LLMClient
from ddi_ai.prompts import load_prompt, render_prompt


class SubAgent:
    """Isolated-context LLM agent.

    Subclasses set ``name`` (prompt directory under ``ddi_ai/prompts``) and
    ``role`` (key in ``llm.router``).
    """

    name: str = "agent"
    role: str | None = None

    def __init__(self, llm: LLMClient, *, prompt_version: str = "v1") -> None:
        self.llm = llm
        self.prompt_version = prompt_version

    @property
    def system_prompt(self) -> str:
        return load_prompt(self.name, "system", self.prompt_version)

    def prompt(self, name: str, **values: Any) -> str:
        """Render ``<name>.md`` for this agent with ``{{key}}`` values."""
        return render_prompt(load_prompt(self.name, name, self.prompt_version), **values)

    def new_conversation(self) -> list[dict[str, Any]]:
        """A new message list holding only the system prompt."""
        return [{"role": "system", "content": self.system_prompt}]

    def __repr__(self) -> str:
        return f"{type(self).__name__}(role={self.role!r}, prompt_version={self.prompt_version!r})"
