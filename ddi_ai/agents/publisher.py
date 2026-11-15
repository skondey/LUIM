"""Publisher sub-agent: the DELIVER phase (task 26.3; Req 2.10, 4.16, 5.13).

Steps:

1. **Gate.** ``courses/<slug>/qa/report.json`` (QA Critic, task 24.4) must hold
   ``"publish_allowed": true``. Otherwise publishing is refused, unless
   ``force_draft`` is set: the course is then published as a *draft* and marked
   so in the manifest, landing page and notification.
2. **Package** (:mod:`ddi_ai.publisher.packager`): learner/instructor split,
   ``course.json`` manifest, landing page, trailer plan.
3. **Upload** (:mod:`ddi_ai.publisher.uploader`) to ``published/<slug>/<version>/``
   with signed URLs.
4. **Summary** ``courses/<slug>/package/summary.md`` (what was built, what needs
   human review), also uploaded as ``instructor/summary.md``.
5. **Notify** through a :class:`Notifier`: ``LogNotifier`` (default),
   ``WebhookNotifier`` (JSON POST, optional ``X-DDI-Signature`` HMAC header) or
   ``SlackNotifier`` (incoming webhook). Webhook/Slack URLs pass the SSRF guard
   :func:`ddi_ai.research.search.ensure_safe_url`; redirects are not followed.
   A failed notification is reported, it does not undo the publish.

CLI::

    python -m ddi_ai.agents.publisher --slug docker [--force-draft] [--render-trailer]
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx

from ddi_ai.compat.legacy_names import WEBHOOK_SIGNATURE_HEADER, WEBHOOK_TIMESTAMP_HEADER
from ddi_ai.publisher.packager import (
    SUMMARY_NAME,
    CoursePackager,
    PackageResult,
    course_prefix,
    package_prefix,
)
from ddi_ai.publisher.uploader import PackageUploader, SignedUrlSigner, UploadResult
from ddi_ai.research.search import ensure_safe_url
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = WEBHOOK_SIGNATURE_HEADER
TIMESTAMP_HEADER = WEBHOOK_TIMESTAMP_HEADER


class PublisherError(Exception):
    """Publishing failed."""


class PublishRefusedError(PublisherError):
    """The QA gate did not allow publishing."""


class NotificationError(PublisherError):
    """A notifier could not deliver its message."""


# ----------------------------------------------------------------- gate


@dataclass
class GateResult:
    allowed: bool
    reason: str
    report: dict[str, Any] | None = None


def read_gate(storage: FileStorage, slug: str) -> GateResult:
    key = f"{course_prefix(slug)}/qa/report.json"
    try:
        report = json.loads(storage.read_bytes(key).decode("utf-8"))
    except FileNotFoundError:
        return GateResult(False, f"{key} not found (run the QA Critic, task 24.4)")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return GateResult(False, f"{key} is not valid JSON: {exc}")
    if not isinstance(report, dict):
        return GateResult(False, f"{key} must hold a JSON object")
    if report.get("publish_allowed") is True:  # strictly the boolean true
        return GateResult(True, "QA report allows publishing", report)
    return GateResult(False, f"{key}: publish_allowed is not true", report)


# ------------------------------------------------------------ notifiers


@runtime_checkable
class Notifier(Protocol):
    async def notify(self, payload: Mapping[str, Any]) -> None: ...


class LogNotifier:
    """Default notifier: one INFO log line."""

    async def notify(self, payload: Mapping[str, Any]) -> None:
        logger.info("course %s: %s", payload.get("event"), json.dumps(payload, sort_keys=True))


def webhook_signature(secret: bytes, timestamp: str, body: bytes) -> str:
    """``sha256=<hex>`` of ``HMAC(secret, "<timestamp>." + body)``."""
    return "sha256=" + hmac.new(secret, timestamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()


async def _post_json(
    url: str, body: bytes, headers: Mapping[str, str], *, client: httpx.AsyncClient | None,
    timeout: float, allow_private: bool,
) -> None:
    await ensure_safe_url(url, allow_private=allow_private)
    owned = client is None
    client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        resp = await client.post(url, content=body, headers={"Content-Type": "application/json", **headers})
    except httpx.HTTPError as exc:
        raise NotificationError(f"notification request failed: {type(exc).__name__}") from exc
    finally:
        if owned:
            await client.aclose()
    if resp.status_code >= 300:
        raise NotificationError(f"notification endpoint answered HTTP {resp.status_code}")


class WebhookNotifier:
    """POSTs the payload as JSON; signs it when a secret is configured."""

    def __init__(
        self, url: str, *, secret: bytes | None = None, client: httpx.AsyncClient | None = None,
        timeout: float = 10.0, allow_private: bool = False,
    ) -> None:
        self.url, self.secret, self.client = url, secret, client
        self.timeout, self.allow_private = timeout, allow_private

    async def notify(self, payload: Mapping[str, Any]) -> None:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        headers: dict[str, str] = {}
        if self.secret:
            ts = str(int(time.time()))
            headers[TIMESTAMP_HEADER] = ts
            headers[SIGNATURE_HEADER] = webhook_signature(self.secret, ts, body)
        await _post_json(self.url, body, headers, client=self.client, timeout=self.timeout,
                         allow_private=self.allow_private)


class SlackNotifier:
    """Slack incoming webhook (the URL itself is the secret; never logged)."""

    def __init__(self, webhook_url: str, *, client: httpx.AsyncClient | None = None, timeout: float = 10.0) -> None:
        if not webhook_url.startswith("https://"):
            raise ValueError("Slack webhook URL must be https")
        self._url, self.client, self.timeout = webhook_url, client, timeout

    async def notify(self, payload: Mapping[str, Any]) -> None:
        text = (
            f"{payload.get('title')} ({payload.get('slug')} {payload.get('version')}): "
            f"{payload.get('status')}. {payload.get('review_flag_count', 0)} item(s) need review."
        )
        if payload.get("landing_url"):
            text += f" Landing page: {payload['landing_url']}"
        body = json.dumps({"text": text}).encode("utf-8")
        await _post_json(self._url, body, {}, client=self.client, timeout=self.timeout, allow_private=False)


def notifier_from_config(config: Any, *, client: httpx.AsyncClient | None = None) -> Notifier:
    publish, secrets = config.publish, config.secrets
    if publish.notifier == "webhook":
        if not publish.webhook_url:
            raise PublisherError("publish.notifier is 'webhook' but publish.webhook_url is not set")
        secret = secrets.ddi_webhook_secret.get_secret_value().encode("utf-8") if secrets.ddi_webhook_secret else None
        return WebhookNotifier(publish.webhook_url, secret=secret, client=client, timeout=publish.webhook_timeout_seconds)
    if publish.notifier == "slack":
        if secrets.slack_webhook_url is None:
            raise PublisherError("publish.notifier is 'slack' but SLACK_WEBHOOK_URL is not set")
        return SlackNotifier(secrets.slack_webhook_url.get_secret_value(), client=client,
                             timeout=publish.webhook_timeout_seconds)
    return LogNotifier()


# -------------------------------------------------------------- summary


def render_summary(
    pkg: PackageResult, upload: UploadResult, gate: GateResult, *, draft: bool, notification: str
) -> str:
    m = pkg.manifest
    lessons = [lesson for s in m.get("seasons", []) for lesson in s.get("lessons", [])]
    with_video = sum(1 for lesson in lessons if lesson.get("video"))
    lines = [
        f"# Publish summary: {m.get('title')}",
        "",
        f"- Slug / version: `{pkg.slug}` / `{pkg.version}`",
        f"- Status: {'DRAFT (QA gate not passed or draft forced)' if draft else 'published'}",
        f"- QA gate: {gate.reason}",
        f"- Published to: `{upload.target_prefix}/`",
        f"- Notification: {notification}",
        "",
        "## What was built",
        "",
        f"- {len(m.get('seasons', []))} seasons, {len(lessons)} lessons ({with_video} with video), "
        f"{m.get('duration_minutes', 0)} planned minutes",
        f"- {len(m.get('files', []))} learner/public files, {len(pkg.instructor_files)} instructor-only files",
        f"- Uploaded {len(upload.uploaded)} file(s), {len(upload.skipped)} unchanged",
        f"- Landing page: landing.html / landing.md; trailer: {m.get('trailer', {}).get('status')}",
        "",
        "## Needs human review",
        "",
    ]
    review = list(m.get("review_flags") or []) + [f"packaging: {w}" for w in pkg.warnings]
    lines += [f"- [ ] {item}" for item in review] or ["- Nothing flagged."]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------ publisher


@dataclass
class PublishResult:
    slug: str
    version: str
    draft: bool
    gate: GateResult
    package: PackageResult
    upload: UploadResult
    summary_key: str
    notified: bool
    warnings: list[str] = field(default_factory=list)


class Publisher:
    """Gate -> package -> upload -> summary -> notify."""

    def __init__(
        self,
        storage: FileStorage,
        signer: SignedUrlSigner,
        *,
        target: FileStorage | None = None,
        notifier: Notifier | None = None,
        kit: Any = None,
        prefix: str = "published",
    ) -> None:
        self.storage = storage
        self.target = target or storage
        self.signer = signer
        self.notifier = notifier or LogNotifier()
        self.kit = kit
        self.prefix = prefix

    async def publish(
        self, slug: str, *, force_draft: bool = False, render_trailer: bool = False, runner: Any = None
    ) -> PublishResult:
        gate = read_gate(self.storage, slug)
        if not gate.allowed and not force_draft:
            raise PublishRefusedError(f"refusing to publish {slug!r}: {gate.reason} (use --force-draft for a draft)")
        draft = force_draft
        flags = [] if gate.allowed else [f"QA gate not passed: {gate.reason}"]
        pkg = CoursePackager(self.storage, self.kit).package(
            slug, draft=draft, review_flags=flags, render=render_trailer, runner=runner
        )
        upload = PackageUploader(self.storage, self.target, self.signer, prefix=self.prefix).upload(slug)

        payload = {
            "event": "course.draft" if draft else "course.published",
            "slug": slug,
            "title": pkg.manifest.get("title"),
            "version": pkg.version,
            "status": "draft" if draft else "published",
            "landing_url": upload.landing_url,
            "manifest_url": upload.manifest_url,
            "review_flag_count": len(pkg.manifest.get("review_flags") or []),
            "lesson_count": sum(len(s.get("lessons", [])) for s in pkg.manifest.get("seasons", [])),
        }
        warnings: list[str] = []
        try:
            await self.notifier.notify(payload)
            notified, note = True, f"sent via {type(self.notifier).__name__}"
        except Exception as exc:  # noqa: BLE001 - notification must not undo the publish
            notified, note = False, f"FAILED via {type(self.notifier).__name__}: {exc}"
            warnings.append(f"notification failed: {exc}")
            logger.warning("publish %s: notification failed: %s", slug, exc)

        summary = render_summary(pkg, upload, gate, draft=draft, notification=note).encode("utf-8")
        summary_key = self.storage.save(f"{package_prefix(slug)}/{SUMMARY_NAME}", summary)
        self.target.save(f"{upload.target_prefix}/instructor/{SUMMARY_NAME}", summary)
        return PublishResult(slug, pkg.version, draft, gate, pkg, upload, summary_key, notified, warnings)


# ------------------------------------------------------------------ CLI


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package, gate, upload and announce a course (DELIVER phase).")
    parser.add_argument("--slug", required=True, help="course slug (courses/<slug>/)")
    parser.add_argument("--force-draft", action="store_true", help="publish as a marked draft despite the QA gate")
    parser.add_argument("--render-trailer", action="store_true", help="render trailer.mp4 with ffmpeg")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from ddi_ai.config.loader import load_config
    from ddi_ai.publisher.packager import PackagingError
    from ddi_ai.publisher.uploader import UploadError, signer_from_config
    from ddi_ai.storage.files import StorageError, get_storage

    try:
        config = load_config(args.profile)
        try:
            # A standalone CLI has no run: it packages with the Default_Branding render fields (Req 32.4).
            from ddi_ai.brand.kit import load_brand_kit
            from ddi_ai.branding.render import default_render_snapshot, kit_from_snapshot

            base = load_brand_kit()
            kit = kit_from_snapshot(default_render_snapshot(base_kit=base), base)
        except Exception as exc:  # noqa: BLE001 - packaging works without the kit
            logger.warning("brand kit unavailable: %s", exc)
            kit = None
        publisher = Publisher(
            get_storage(), signer_from_config(config), notifier=notifier_from_config(config),
            kit=kit, prefix=config.publish.prefix,
        )
        result = asyncio.run(publisher.publish(args.slug, force_draft=args.force_draft,
                                               render_trailer=args.render_trailer))
    except (PublisherError, PackagingError, UploadError, StorageError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    status = "DRAFT" if result.draft else "published"
    print(f"{result.slug} {result.version}: {status} -> {result.upload.target_prefix}/")
    print(f"  uploaded {len(result.upload.uploaded)}, unchanged {len(result.upload.skipped)}")
    print(f"  review items: {len(result.package.manifest.get('review_flags') or [])} (see {result.summary_key})")
    if not result.notified:
        print("  warning: notification failed", file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "GateResult",
    "LogNotifier",
    "NotificationError",
    "Notifier",
    "PublishRefusedError",
    "PublishResult",
    "Publisher",
    "PublisherError",
    "SlackNotifier",
    "WebhookNotifier",
    "main",
    "notifier_from_config",
    "read_gate",
    "render_summary",
    "webhook_signature",
]
