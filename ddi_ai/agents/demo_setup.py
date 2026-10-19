"""LLM-derived off-camera setup for a lesson demo (used by the Demo Engineer).

One ``complete_json`` call per failing-prone demo (and one more when a
recording failed, with its error output as context) returns a
:class:`~ddi_ai.demo.setup.DemoSetupDraft`; it is checked by
:func:`~ddi_ai.demo.setup.validate_plan` and rejected as a whole when unsafe.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from ddi_ai.agents.base import SubAgent
from ddi_ai.demo.setup import (
    RECOMMENDED_IMAGES,
    DemoSetupDraft,
    DemoSetupPlan,
    all_placeholders,
    validate_plan,
)
from ddi_ai.llm.client import LLMClient
from ddi_ai.sandbox.models import SandboxSpec

MAX_FAILURE_CHARS = 2000
MAX_FILE_PREVIEW = 600
_PREVIEW_FILES = ("Dockerfile", "compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")


class DemoSetupPlanner(SubAgent):
    name = "demo_engineer"  # prompts in ddi_ai/prompts/demo_engineer/
    role = "sandbox_builder"  # same kind of work and model as sandbox specs

    def __init__(self, llm: LLMClient, *, prompt_version: str = "v1") -> None:
        super().__init__(llm, prompt_version=prompt_version)

    async def derive(
        self,
        *,
        lesson_id: str,
        title: str,
        commands: Sequence[str],
        spec: SandboxSpec,
        reasons: Sequence[str],
        network_enabled: bool,
        warnings: list[str],
        failure: str | None = None,
    ) -> DemoSetupPlan:
        """Validated plan. Raises ``LLMError`` (call failed) or ``SetupRejected`` (unsafe draft)."""
        draft, _ = await self.llm.complete_json(
            self.build_messages(
                lesson_id=lesson_id,
                title=title,
                commands=commands,
                spec=spec,
                reasons=reasons,
                network_enabled=network_enabled,
                failure=failure,
            ),
            DemoSetupDraft,
            role=self.role,
        )
        return validate_plan(draft, commands, warnings)

    def build_messages(
        self,
        *,
        lesson_id: str,
        title: str,
        commands: Sequence[str],
        spec: SandboxSpec,
        reasons: Sequence[str],
        network_enabled: bool,
        failure: str | None,
    ) -> list[dict[str, str]]:
        files = []
        for f in spec.starter_files:
            entry = f.path
            if f.path.rsplit("/", 1)[-1] in _PREVIEW_FILES:
                entry += f" (content: {f.content[:MAX_FILE_PREVIEW]!r})"
            files.append(entry)
        placeholders = all_placeholders(commands)
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "setup",
                    lesson_id=lesson_id,
                    lesson_title=title,
                    commands="\n".join(f"{i}. {c}" for i, c in enumerate(commands, 1)),
                    reasons="\n".join(f"- {r}" for r in reasons) or "- none detected; check anyway",
                    placeholders=", ".join(placeholders) or "none",
                    environment=spec.environment,
                    image=spec.image,
                    dind="yes (starts empty)" if spec.requires_dind else "no",
                    registry="yes" if spec.registry else "no",
                    network="yes" if network_enabled else "no (pulls and installs will fail)",
                    recommended_images=", ".join(RECOMMENDED_IMAGES),
                    starter_files=json.dumps(files, ensure_ascii=False) if files else "none",
                    failure=(failure[:MAX_FAILURE_CHARS] if failure else "none (first attempt)"),
                ),
            }
        )
        return messages


__all__ = ["DemoSetupPlanner"]
