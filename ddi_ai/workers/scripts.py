"""Parallel lesson-script generation (task 9.3; Req 2.8, 5.14).

One *job* per lesson. A job payload is plain JSON (course, topic map, lesson id,
pacing settings, per-job budget), so the same job runs in-process or as a
Celery task; a job *result* is plain JSON too (markdown, script document, cost,
warnings, or an error with a ``retryable`` flag). Workers never write to
storage: the dispatcher's caller saves each result as it arrives.

* :class:`LocalScriptExecutor`: asyncio, at most ``concurrency`` jobs at once.
  Used when ``scripts.executor`` is ``local``, in tests, and as the fallback
  when Redis or a Celery worker is unreachable.
* :class:`CeleryScriptExecutor`: one ``generate_lesson_script`` Celery task per
  job (:mod:`ddi_ai.workers.celery_app`), waits for all of them.
* :class:`ScriptDispatcher`: sends jobs in batches of ``batch_size``, collects
  results, retries retryable failures up to ``max_retries`` times, and splits
  the remaining run budget over each batch so the batch can never exceed it.
  A budget refusal stops the dispatch; unsent lessons are reported as skipped.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Any, Protocol

from pydantic import ValidationError

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.agents.scriptwriter import LexicalResearchRetriever, Scriptwriter, ScriptwriterError
from ddi_ai.config.schema import AppConfig, ScriptsSection
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.course import Course
from ddi_ai.templates.lesson_scripts import LessonTemplateError

logger = logging.getLogger(__name__)

JobPayload = dict[str, Any]
JobResult = dict[str, Any]
LLMFactory = Callable[[Decimal | None], LLMClient]
JobRunner = Callable[..., Awaitable[JobResult]]

_CENT = Decimal("0.0001")
REDIS_PING_TIMEOUT = 1.0
WORKER_PING_TIMEOUT = 1.5


class ExecutorUnavailableError(RuntimeError):
    """The configured executor cannot run jobs (no broker / no worker) and fallback is off."""


# ------------------------------------------------------------------ payloads


def build_payloads(
    course: Course,
    topic_map: TopicMap,
    *,
    lesson_ids: Iterable[str] | None = None,
    notes: Sequence[str] = (),
    profile: str | None = None,
    settings: ScriptsSection | None = None,
    prompt_version: str = "v1",
) -> list[JobPayload]:
    """One JSON payload per lesson (all lessons, or ``lesson_ids`` in course order)."""
    s = settings or ScriptsSection()
    wanted = None if lesson_ids is None else set(lesson_ids)
    course_doc = course.to_dict()
    map_doc = topic_map.to_dict()
    return [
        {
            "lesson_id": lesson.id,
            "course": course_doc,
            "topic_map": map_doc,
            "research_notes": list(notes),
            "profile": profile,
            "prompt_version": prompt_version,
            "words_per_minute": s.words_per_minute,
            "min_section_seconds": s.min_section_seconds,
            "retrieval_k": s.retrieval_k,
            "budget_usd": None,
            "attempt": 1,
        }
        for lesson in course.lessons
        if wanted is None or lesson.id in wanted
    ]


def config_llm_factory(config: AppConfig) -> LLMFactory:
    """LLM client per job; its ceiling is the smaller of the config ceiling and the job budget."""

    def make(budget: Decimal | None) -> LLMClient:
        from ddi_ai.llm.usage import UsageTracker

        tracker = UsageTracker.from_config(config)
        if budget is not None:
            tracker.ceiling_usd = budget if tracker.ceiling_usd is None else min(tracker.ceiling_usd, budget)
        return LLMClient(config, tracker=tracker)

    return make


def failure_result(
    lesson_id: str,
    error: str,
    *,
    retryable: bool,
    budget_exceeded: bool = False,
    cost_usd: Decimal | str = Decimal(0),
    tokens: int = 0,
    account_error: dict[str, Any] | None = None,
    attempt: int = 1,
) -> JobResult:
    return {
        "lesson_id": lesson_id,
        "ok": False,
        "error": error,
        "retryable": retryable,
        "budget_exceeded": budget_exceeded,
        "cost_usd": str(cost_usd),
        "tokens": int(tokens),
        "warnings": [],
        "attempt": attempt,
        # {"kind", "provider", "message"} for an LLMAccountError (no credit / bad key):
        # the dispatcher stops and the caller re-raises it so the run fails.
        "account_error": account_error,
    }


def account_error_payload(exc: LLMAccountError) -> dict[str, Any]:
    """JSON-safe form of an :class:`LLMAccountError` (job results cross Celery)."""
    return {"kind": exc.kind, "provider": exc.provider, "message": str(exc)}


def account_error_from_payload(data: dict[str, Any]) -> LLMAccountError:
    kind = str(data.get("kind") or "billing")
    if kind not in LLMAccountError.KINDS:
        kind = "billing"
    return LLMAccountError(str(data.get("message") or "LLM account error"), kind=kind,
                           provider=data.get("provider"))


def _spent(llm: LLMClient | None) -> tuple[Decimal, int]:
    if llm is None:
        return Decimal(0), 0
    return Decimal(str(llm.usage.cost_usd)), int(llm.usage.total_tokens)


async def run_lesson_job(payload: JobPayload, *, llm_factory: LLMFactory | None = None) -> JobResult:
    """Script one lesson from a payload. Never raises for expected failures."""
    lesson_id = str(payload.get("lesson_id") or "?")
    attempt = int(payload.get("attempt") or 1)
    llm: LLMClient | None = None

    def fail(exc: BaseException, *, retryable: bool, budget: bool = False) -> JobResult:
        cost, tokens = _spent(llm)
        account = account_error_payload(exc) if isinstance(exc, LLMAccountError) else None
        return failure_result(
            lesson_id, f"{type(exc).__name__}: {exc}", retryable=retryable, budget_exceeded=budget,
            cost_usd=cost, tokens=tokens, account_error=account, attempt=attempt,
        )

    try:
        course = Course.model_validate(payload["course"])
        topic_map = TopicMap.model_validate(payload["topic_map"])
        budget = payload.get("budget_usd")
        if llm_factory is None:
            from ddi_ai.config.loader import load_config

            llm_factory = config_llm_factory(load_config(payload.get("profile")))
        llm = llm_factory(Decimal(str(budget)) if budget is not None else None)
        retriever = LexicalResearchRetriever.from_topic_map(topic_map, notes=payload.get("research_notes") or [])
        writer = Scriptwriter(
            llm,
            retriever,
            prompt_version=str(payload.get("prompt_version") or "v1"),
            words_per_minute=payload.get("words_per_minute"),
            min_section_seconds=payload.get("min_section_seconds"),
            retrieval_k=payload.get("retrieval_k"),
            # Set by ScriptHandler (run param demo_emphasis / video.demo_ratio_target); None -> config.
            demo_ratio_target=payload.get("demo_ratio_target"),
        )
        script = await writer.write(course, lesson_id, topic_map)
    except BudgetExceededError as exc:
        return fail(exc, retryable=False, budget=True)
    except (LLMConfigError, LLMAccountError) as exc:
        return fail(exc, retryable=False)
    except (LLMError, LessonTemplateError) as exc:
        return fail(exc, retryable=True)
    except (ScriptwriterError, ValidationError, KeyError, ValueError) as exc:
        return fail(exc, retryable=False)
    return {
        "lesson_id": script.lesson_id,
        "ok": True,
        "course_slug": script.document.course_slug,
        "markdown": script.markdown,
        "script": script.document.to_dict(),
        "cost_usd": str(script.cost_usd),
        "tokens": script.tokens,
        "warnings": list(script.warnings),
        "attempt": attempt,
    }


def run_lesson_job_sync(payload: JobPayload, *, llm_factory: LLMFactory | None = None) -> JobResult:
    """:func:`run_lesson_job` for synchronous callers (Celery workers)."""
    return asyncio.run(run_lesson_job(payload, llm_factory=llm_factory))


def _require_no_running_loop(name: str) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(f"{name}.execute is synchronous; use `await aexecute(...)` inside an event loop")


# ----------------------------------------------------------------- executors


class ScriptExecutor(Protocol):
    name: str

    def execute(self, payloads: Sequence[JobPayload]) -> list[JobResult]:
        """Run every payload; return one result per payload, in order."""
        ...


class LocalScriptExecutor:
    """In-process asyncio executor with at most ``concurrency`` jobs in flight."""

    name = "local"

    def __init__(
        self,
        llm_factory: LLMFactory | None = None,
        *,
        concurrency: int = 4,
        timeout_seconds: float | None = None,
        job_runner: JobRunner = run_lesson_job,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self.llm_factory = llm_factory
        self.concurrency = concurrency
        self.timeout_seconds = timeout_seconds
        self.job_runner = job_runner

    async def aexecute(self, payloads: Sequence[JobPayload]) -> list[JobResult]:
        semaphore = asyncio.Semaphore(self.concurrency)

        async def one(payload: JobPayload) -> JobResult:
            lesson_id = str(payload.get("lesson_id") or "?")
            attempt = int(payload.get("attempt") or 1)
            async with semaphore:
                try:
                    return await asyncio.wait_for(
                        self.job_runner(payload, llm_factory=self.llm_factory), self.timeout_seconds
                    )
                except TimeoutError:
                    return failure_result(
                        lesson_id, f"timed out after {self.timeout_seconds}s", retryable=True, attempt=attempt
                    )
                except LLMAccountError as exc:
                    return failure_result(lesson_id, f"{type(exc).__name__}: {exc}", retryable=False,
                                          account_error=account_error_payload(exc), attempt=attempt)
                except Exception as exc:  # noqa: BLE001 - one lesson must not sink the batch
                    logger.exception("script job %s crashed", lesson_id)
                    return failure_result(
                        lesson_id, f"{type(exc).__name__}: {exc}", retryable=True, attempt=attempt
                    )

        return list(await asyncio.gather(*(one(p) for p in payloads)))

    def execute(self, payloads: Sequence[JobPayload]) -> list[JobResult]:
        _require_no_running_loop("LocalScriptExecutor")
        return asyncio.run(self.aexecute(payloads))


class CeleryScriptExecutor:
    """One Celery task per job; waits for all results (``timeout_seconds`` for the whole batch)."""

    name = "celery"

    def __init__(self, app: Any = None, *, timeout_seconds: float = 900.0) -> None:
        if app is None:
            from ddi_ai.workers.celery_app import app as default_app

            app = default_app
        self.app = app
        self.timeout_seconds = timeout_seconds

    def execute(self, payloads: Sequence[JobPayload]) -> list[JobResult]:
        from celery.exceptions import TimeoutError as CeleryTimeoutError

        from ddi_ai.workers.celery_app import TASK_NAME

        task = self.app.tasks[TASK_NAME]
        try:
            handles = [task.apply_async(args=[dict(p)]) for p in payloads]
        except Exception as exc:  # noqa: BLE001 - kombu raises several connection error types
            raise ExecutorUnavailableError(f"could not submit script tasks: {type(exc).__name__}: {exc}") from exc

        deadline = time.monotonic() + self.timeout_seconds
        results: list[JobResult] = []
        for payload, handle in zip(payloads, handles):
            lesson_id = str(payload.get("lesson_id") or "?")
            attempt = int(payload.get("attempt") or 1)
            try:
                value = handle.get(timeout=max(0.1, deadline - time.monotonic()), propagate=False)
            except CeleryTimeoutError:
                try:
                    handle.revoke()
                except Exception:  # noqa: BLE001 - best effort
                    pass
                results.append(
                    failure_result(lesson_id, f"timed out after {self.timeout_seconds}s", retryable=True, attempt=attempt)
                )
                continue
            if isinstance(value, dict) and "ok" in value:
                results.append(value)
            else:
                error = f"{type(value).__name__}: {value}" if isinstance(value, BaseException) else repr(value)
                results.append(failure_result(lesson_id, f"task failed: {error}", retryable=True, attempt=attempt))
        return results


def celery_unavailable_reason(app: Any, redis_url: str, *, timeout: float = REDIS_PING_TIMEOUT) -> str | None:
    """Why the Celery executor cannot run now (``None`` = Redis answers and a worker is up)."""
    if getattr(app.conf, "task_always_eager", False):
        return None
    try:
        import redis

        client = redis.Redis.from_url(redis_url, socket_connect_timeout=timeout, socket_timeout=timeout)
        try:
            client.ping()
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001
        return f"Redis broker unreachable ({type(exc).__name__})"
    try:
        replies = app.control.ping(timeout=WORKER_PING_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return f"Celery worker ping failed ({type(exc).__name__})"
    if not replies:
        return "no Celery worker answered a ping"
    return None


def concurrency_for(config: AppConfig) -> int:
    return config.scripts.concurrency or config.orchestrator.parallel_tasks


def select_executor(
    config: AppConfig,
    *,
    llm_factory: LLMFactory | None = None,
    celery_app: Any = None,
) -> tuple[ScriptExecutor, list[str]]:
    """The configured executor and notes (e.g. why Celery fell back to local)."""
    s = config.scripts
    local = LocalScriptExecutor(
        llm_factory or config_llm_factory(config),
        concurrency=concurrency_for(config),
        timeout_seconds=float(s.task_timeout_seconds),
    )
    if s.executor == "local":
        return local, []
    if celery_app is None:
        from ddi_ai.workers.celery_app import app as celery_app
    reason = celery_unavailable_reason(celery_app, config.redis.url)
    if reason is None:
        return CeleryScriptExecutor(celery_app, timeout_seconds=float(s.task_timeout_seconds)), []
    if not s.fallback_to_local:
        raise ExecutorUnavailableError(f"scripts.executor is celery but {reason}")
    return local, [f"celery unavailable ({reason}); scripts run in-process"]


# ---------------------------------------------------------------- dispatcher


@dataclass
class DispatchReport:
    executor: str
    results: dict[str, JobResult] = field(default_factory=dict)  # lesson id -> successful result
    failed: dict[str, str] = field(default_factory=dict)  # lesson id -> last error
    skipped: list[str] = field(default_factory=list)  # never sent (budget exhausted)
    attempts: dict[str, int] = field(default_factory=dict)
    cost_usd: Decimal = Decimal(0)
    tokens: int = 0
    budget_exhausted: bool = False
    elapsed_seconds: float = 0.0
    # Set when a job hit an LLMAccountError (no credit / bad key); dispatch stops.
    account_error: dict[str, Any] | None = None

    def raise_for_account_error(self) -> None:
        """Re-raise a job's :class:`LLMAccountError` (the run must fail, not degrade)."""
        if self.account_error is not None:
            raise account_error_from_payload(self.account_error)

    @property
    def ok(self) -> bool:
        return not self.failed and not self.skipped


class ScriptDispatcher:
    """Fan out script jobs, collect results, retry failures, respect the budget."""

    def __init__(
        self,
        executor: ScriptExecutor,
        *,
        batch_size: int = 4,
        max_retries: int = 2,
        budget_usd: Decimal | None = None,
        on_result: Callable[[JobResult], None] | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self.executor = executor
        self.batch_size = batch_size
        self.max_retries = max_retries
        self.budget_usd = None if budget_usd is None else Decimal(str(budget_usd))
        self.on_result = on_result

    def _remaining(self, report: DispatchReport) -> Decimal | None:
        return None if self.budget_usd is None else self.budget_usd - report.cost_usd

    def dispatch(self, payloads: Sequence[JobPayload]) -> DispatchReport:
        started = time.monotonic()
        report = DispatchReport(executor=getattr(self.executor, "name", type(self.executor).__name__))
        queue: deque[JobPayload] = deque({**p, "attempt": int(p.get("attempt") or 1)} for p in payloads)
        while queue:
            remaining = self._remaining(report)
            batch = [queue.popleft() for _ in range(min(self.batch_size, len(queue)))]
            per_job: Decimal | None = None
            if remaining is not None:
                per_job = (remaining / len(batch)).quantize(_CENT, rounding=ROUND_DOWN)
                if per_job <= 0:
                    report.budget_exhausted = True
                    queue.extendleft(reversed(batch))
                    break
            sent = [{**p, "budget_usd": None if per_job is None else str(per_job)} for p in batch]
            results = self.executor.execute(sent)
            if len(results) != len(sent):
                raise RuntimeError(f"executor returned {len(results)} results for {len(sent)} jobs")
            for payload, result in zip(sent, results):
                lesson_id = payload["lesson_id"]
                report.attempts[lesson_id] = payload["attempt"]
                report.cost_usd += Decimal(str(result.get("cost_usd") or 0))
                report.tokens += int(result.get("tokens") or 0)
                if result.get("ok"):
                    report.results[lesson_id] = result
                    report.failed.pop(lesson_id, None)
                    if self.on_result is not None:
                        self.on_result(result)
                    continue
                error = str(result.get("error") or "unknown error")
                if isinstance(result.get("account_error"), dict):
                    # Every later call would fail the same way: stop, never retry.
                    report.account_error = report.account_error or dict(result["account_error"])
                    report.failed[lesson_id] = error
                elif result.get("budget_exceeded"):
                    report.budget_exhausted = True
                    report.failed[lesson_id] = error
                elif result.get("retryable") and payload["attempt"] <= self.max_retries:
                    logger.warning("script %s failed (attempt %d), retrying: %s", lesson_id, payload["attempt"], error)
                    report.failed[lesson_id] = error
                    queue.append({**payload, "attempt": payload["attempt"] + 1, "budget_usd": None})
                else:
                    report.failed[lesson_id] = error
            if report.budget_exhausted or report.account_error is not None:
                break
        # Anything still queued was never (re)sent.
        for payload in queue:
            lesson_id = payload["lesson_id"]
            if lesson_id not in report.failed:
                report.skipped.append(lesson_id)
        report.elapsed_seconds = round(time.monotonic() - started, 3)
        return report


__all__ = [
    "CeleryScriptExecutor",
    "DispatchReport",
    "ExecutorUnavailableError",
    "LocalScriptExecutor",
    "ScriptDispatcher",
    "account_error_from_payload",
    "account_error_payload",
    "ScriptExecutor",
    "build_payloads",
    "celery_unavailable_reason",
    "concurrency_for",
    "config_llm_factory",
    "failure_result",
    "run_lesson_job",
    "run_lesson_job_sync",
    "select_executor",
]
