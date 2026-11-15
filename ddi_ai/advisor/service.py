"""Luim_Advisor service built on the existing Assistant framework.

The service owns the advisor interview state only for the current turn.  The browser
sends a validated :class:`~ddi_ai.advisor.brief.CourseBrief` with every request;
recommendations are then calculated from the injected public catalogue.  No advisor
LLM client or chat endpoint is introduced here.  ``LLMClientAssistant`` is the same
adapter used by ``ddi_ai.assistant.service.AssistantService``.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from ddi_ai.access.model import Subject
from ddi_ai.advisor.brief import CourseBrief, Slot, next_slot
from ddi_ai.advisor.prompt import build_messages, build_advisor_prompt
from ddi_ai.advisor.recommend import Recommendation, recommend
from ddi_ai.assistant.guard import (
    DONT_KNOW_MESSAGE,
    REFUSAL_MESSAGE,
    AssistantGuard,
    check_message,
    check_plan_facts,
    filter_response,
    leaks_system_prompt,
    scan_sensitive,
)
from ddi_ai.assistant.kb import KnowledgeBase, load_knowledge_base
from ddi_ai.assistant.response import AssistantResponse, parse
from ddi_ai.assistant.service import (
    PROVIDER_CONFIG_MESSAGE,
    UNAVAILABLE_MESSAGE,
    AssistantLLM,
    LLMClientAssistant,
)
from ddi_ai.llm.errors import LLMAccountError, LLMConfigError

if False:  # pragma: no cover - type checkers can resolve these without runtime imports
    from ddi_ai.billing.catalogue import CatalogueEntry, CatalogueService
    from ddi_ai.config.schema import AppConfig

logger = logging.getLogger(__name__)

__all__ = ["AdvisorService", "AdvisorTurn"]


class _CatalogueSource(Protocol):
    async def listed(self) -> Iterable[Any]: ...


@dataclass(frozen=True)
class AdvisorTurn:
    """The advisor payload added to the existing Assistant response."""

    message: str
    next_slot: str | None
    question: str | None
    recommendations: tuple[Recommendation, ...] = ()

    @property
    def has_recommendations(self) -> bool:
        return bool(self.recommendations)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready representation used by the chat route."""
        return {
            "message": self.message,
            "next_slot": self.next_slot,
            "question": self.question,
            "recommendations": [item.model_dump() for item in self.recommendations],
        }


class AdvisorService:
    """Run one guarded advisor turn.

    ``listed`` may be an iterable of ``CatalogueEntry`` objects, a callable returning
    one, or an async callable.  In production the preferred injection is a
    ``CatalogueService`` via ``catalogue``; its ``listed`` method applies the public
    catalogue rule before recommendation scoring.  Tests can inject a small iterable
    without a database.
    """

    def __init__(
        self,
        llm: AssistantLLM | Any | None = None,
        guard: AssistantGuard | Any | None = None,
        listed: Iterable[Any] | Callable[[], Any] | None = None,
        *,
        catalogue: _CatalogueSource | Any | None = None,
        names: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self.llm = llm
        self.guard = guard
        self.listed = listed
        self.catalogue = catalogue
        # The Assistant's Org-names source (``OrgNames``); without it the configured app name is used.
        self.names = names

    async def _product_name(self, config: Any) -> str:
        """The Org Product_Name the Assistant resolves, else the configured ``app.name``."""
        if self.names is not None:
            return (await self.names()).product_name
        return config.app.name

    async def turn(
        self,
        subject: Subject,
        brief: CourseBrief,
        message: str,
        config: Any,
    ) -> AdvisorTurn:
        """Validate, answer and guard one advisor turn.

        Provider failures are deliberately converted to the same public messages as
        the Assistant service.  A failed provider can never return recommendations.
        """
        active_guard = self._guard_for(config)
        checked = self._check_message(active_guard, message, config)
        if not checked.ok:
            return AdvisorTurn(
                message=checked.error_message or DONT_KNOW_MESSAGE,
                next_slot=next_slot(brief).value if next_slot(brief) is not None else None,
                question=None,
            )
        text = checked.text

        secrets = tuple(getattr(active_guard, "secrets", ()) or ())
        allowed = tuple(getattr(active_guard, "allowed_values", ()) or ())
        if scan_sensitive(text, secrets=secrets, allowed=allowed) is not None:
            # The message never reaches the provider.  This is the Assistant guard's
            # refusal path, without echoing the sensitive value.
            return AdvisorTurn(
                message=REFUSAL_MESSAGE,
                next_slot=next_slot(brief).value if next_slot(brief) is not None else None,
                question=None,
            )

        slot = next_slot(brief)
        product_name = await self._product_name(config)
        system_prompt = build_advisor_prompt(slot, brief, product_name)
        try:
            reply = await self._reply(subject, brief, text, slot, config, product_name)
        except (LLMConfigError, LLMAccountError) as exc:
            logger.error("advisor: AI provider is not configured (%s)", type(exc).__name__)
            return AdvisorTurn(
                message=PROVIDER_CONFIG_MESSAGE,
                next_slot=slot.value if slot is not None else None,
                question=None,
            )
        except Exception as exc:  # noqa: BLE001 - provider errors fail closed
            logger.warning("advisor: AI provider unavailable (%s)", type(exc).__name__)
            return AdvisorTurn(
                message=UNAVAILABLE_MESSAGE,
                next_slot=slot.value if slot is not None else None,
                question=None,
            )

        parsed = self._parse_reply(reply, getattr(active_guard, "max_actions", 3))
        if parsed is None:
            return AdvisorTurn(
                message=UNAVAILABLE_MESSAGE,
                next_slot=slot.value if slot is not None else None,
                question=None,
            )

        guarded = self._guard_reply(parsed, subject, active_guard, system_prompt)
        message_out = guarded.message

        # Do not offer catalogue choices while the topic slot is empty.  This keeps
        # the slot invariant even when the reason or goal happens to match a course.
        recommendations: tuple[Recommendation, ...] = ()
        if slot is None:
            entries = await self._listed_courses(config)
            recommendations = tuple(recommend(brief, entries))

        return AdvisorTurn(
            message=message_out,
            next_slot=slot.value if slot is not None else None,
            question=message_out if slot is not None else None,
            recommendations=recommendations,
        )

    def _guard_for(self, config: Any) -> Any:
        if self.guard is not None:
            return self.guard
        try:
            kb = load_knowledge_base(config)
            return AssistantGuard.from_config(config, kb, secrets=self._secret_values(config))
        except Exception as exc:  # pragma: no cover - wiring supplies a valid config in production
            logger.warning("advisor: unable to initialise Assistant guard (%s)", type(exc).__name__)
            return _FallbackGuard(config)

    @staticmethod
    def _secret_values(config: Any) -> tuple[str, ...]:
        section = getattr(config, "secrets", None)
        if section is None:
            return ()
        values: list[str] = []
        for name in getattr(type(section), "model_fields", {}) or ():
            value = getattr(section, name, None)
            if value is not None and hasattr(value, "get_secret_value"):
                value = value.get_secret_value()
            if isinstance(value, str) and value.strip():
                values.append(value)
        return tuple(values)

    @staticmethod
    def _check_message(guard: Any, message: str, config: Any) -> Any:
        check = getattr(guard, "check_message", None)
        if callable(check):
            return check(message)
        max_chars = getattr(getattr(config, "assistant", None), "max_message_chars", 2000)
        return check_message(message, max_chars)

    async def _reply(
        self,
        subject: Subject,
        brief: CourseBrief,
        message: str,
        slot: Slot | None,
        config: Any,
        product_name: str,
    ) -> AssistantResponse:
        del subject  # the subject is used by the guard; no identity data enters the advisor prompt
        llm = self.llm or LLMClientAssistant(config)
        messages = build_messages(slot, brief, message, product_name)

        stream = getattr(llm, "stream", None)
        if callable(stream):
            result = stream(messages)
            if inspect.isawaitable(result):
                result = await result
            parts: list[str] = []
            async for item in result:
                if isinstance(item, str):
                    parts.append(item)
                elif hasattr(item, "text") and isinstance(item.text, str):
                    parts.append(item.text)
            return self._parse_reply("".join(parts), 3) or self._raise_bad_reply()

        for method_name in ("reply", "complete"):
            method = getattr(llm, method_name, None)
            if not callable(method):
                continue
            value = method(messages)
            if inspect.isawaitable(value):
                value = await value
            if hasattr(value, "text") and isinstance(value.text, str):
                value = value.text
            return self._parse_reply(value, 3) or self._raise_bad_reply()
        raise RuntimeError("advisor LLM does not implement stream, reply or complete")

    @staticmethod
    def _raise_bad_reply() -> AssistantResponse:
        raise ValueError("advisor provider returned an invalid Assistant_Response")

    @staticmethod
    def _parse_reply(value: Any, max_actions: int) -> AssistantResponse | None:
        if isinstance(value, AssistantResponse):
            return value
        if isinstance(value, Mapping):
            value = json.dumps(dict(value), ensure_ascii=False)
        if not isinstance(value, (str, bytes, bytearray)):
            return None
        try:
            return parse(value, max_actions=max_actions)
        except Exception:
            # The existing Assistant expects structured JSON.  Accepting plain text
            # here keeps provider adapters and small test fakes interoperable, while
            # still passing that text through the complete guard below.
            text = value.decode("utf-8") if isinstance(value, (bytes, bytearray)) else value
            if not text.strip():
                return None
            try:
                return AssistantResponse(message=text.strip())
            except ValueError:
                return None

    def _guard_reply(self, response: AssistantResponse, subject: Subject, guard: Any, prompt: str) -> AssistantResponse:
        # Run the named checks explicitly before delegating to AssistantGuard.filter.
        # ``filter`` repeats them as part of the canonical framework pipeline; the
        # explicit calls make this boundary safe for lightweight guard test doubles.
        leaked = leaks_system_prompt(response.message, prompt)
        kb = getattr(guard, "kb", None)
        plan_facts: list[Mapping[str, str]] = []
        if isinstance(kb, KnowledgeBase):
            plan_facts = [dict(entry.facts) for entry in kb.entries if entry.source == "plan"]
        mismatch = check_plan_facts(response.message, plan_facts)
        if leaked or mismatch is not None:
            response = AssistantResponse(message=REFUSAL_MESSAGE, unknown=True)

        # Use the framework function directly for the real bound guard so the
        # advisor's legitimate vocabulary (learning topic/reason/goal) is treated
        # as platform-topic text. This extends only the topic vocabulary; sensitive,
        # leak, plan-fact and action rules remain the same guard rules.
        if isinstance(guard, AssistantGuard):
            advisor_phrases = (
                *guard.topic_phrases,
                "course advisor",
                "course topic",
                "learning topic",
                "learning reason",
                "professional goal",
            )
            result = filter_response(
                response,
                subject,
                kb=guard.kb,
                allowlist=guard.allowlist,
                max_actions=guard.max_actions,
                secrets=guard.secrets,
                allowed_values=guard.allowed_values,
                system_prompt=prompt,
                topic_check=guard.topic_check,
                topic_phrases=advisor_phrases,
            )
            return result.response

        bound_filter = getattr(guard, "filter", None)
        if callable(bound_filter):
            result = bound_filter(response, subject, system_prompt=prompt)
            return getattr(result, "response", result)

        result = filter_response(
            response,
            subject,
            kb=kb if isinstance(kb, KnowledgeBase) else KnowledgeBase(),
            system_prompt=prompt,
            topic_check=False,
        )
        return result.response

    async def _listed_courses(self, config: Any) -> list[Any]:
        source: Any = self.listed
        if source is None and self.catalogue is not None:
            source = getattr(self.catalogue, "listed", self.catalogue)
        if source is None:
            source = getattr(config, "catalogue", None)
            if source is None:
                source = getattr(config, "catalogue_service", None)
                if source is not None:
                    source = getattr(source, "listed", source)
        if source is None:
            return []
        value = source() if callable(source) else source
        if inspect.isawaitable(value):
            value = await value
        return list(value or ())


class _FallbackGuard:
    """Minimal fail-closed guard used only when application wiring is unavailable."""

    max_actions = 3
    secrets: tuple[str, ...] = ()
    allowed_values: tuple[str, ...] = ()
    kb = KnowledgeBase()

    def __init__(self, config: Any) -> None:
        self.max_message_chars = getattr(getattr(config, "assistant", None), "max_message_chars", 2000)

    def check_message(self, message: str) -> Any:
        return check_message(message, self.max_message_chars)

    def filter(self, response: AssistantResponse, subject: Subject, **_: Any) -> Any:
        return filter_response(response, subject, kb=self.kb, topic_check=False)
