"""DELIVER phase: packaging (26.1), signed upload (26.2), Publisher agent (26.3)."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from ddi_ai.agents.publisher import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    Publisher,
    PublishRefusedError,
    WebhookNotifier,
    webhook_signature,
)
from ddi_ai.publisher.packager import CoursePackager, audience_for, render_landing_html
from ddi_ai.publisher.uploader import PackageUploader, SignatureError, SignedUrlSigner
from ddi_ai.research.search import UnsafeURLError
from ddi_ai.storage.files import LocalFileStorage

SLUG = "docker"
KEY = b"k" * 32
EVIL = '<script>alert("x")</script>'


def _course() -> dict:
    return {
        "slug": SLUG,
        "title": f"Docker {EVIL}",
        "program_name": "Docker",
        "level": "beginner",
        "learning_outcomes": [{"statement": "Run containers & images"}],
        "synthetic_voice_disclosure": "Narration uses a synthetic voice.",
        "seasons": [
            {"number": 1, "title": "Basics", "lessons": [
                {"id": "s01e01", "title": "What is Docker", "duration_minutes": 8},
                {"id": "s01e02", "title": "Images", "duration_minutes": 10},
            ]},
        ],
    }


def _edl(lesson_id: str) -> dict:
    return {
        "lesson_id": lesson_id, "fps": 30, "duration_seconds": 60.0, "warnings": [],
        "entries": [
            {"id": "t", "section": "title_card", "start_frame": 0, "frames": 90},
            {"id": "c", "section": "concept", "start_frame": 90, "frames": 600, "heading": "Containers"},
        ],
    }


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    s = LocalFileStorage(tmp_path / "storage")
    base = f"courses/{SLUG}"
    s.save(f"{base}/spec/course.json", json.dumps(_course()).encode())
    s.save(f"{base}/spec/design.md", b"internal design")
    s.save(f"{base}/videos/s01e01.mp4", b"mp4-bytes-1")
    s.save(f"{base}/videos/s01e01.vtt", b"WEBVTT\n")
    s.save(f"{base}/videos/s01e01.edl.json", json.dumps(_edl("s01e01")).encode())
    s.save(f"{base}/thumbnails/cover-16x9.png", b"png")
    s.save(f"{base}/quizzes/s01.json", b"{}")
    s.save(f"{base}/assessments/s01/project.md", b"brief")
    s.save(f"{base}/assessments/s01/solutions/answer.py", b"print('secret')")
    return s


def _gate(storage: LocalFileStorage, allowed: bool) -> None:
    storage.save(f"courses/{SLUG}/qa/report.json", json.dumps({"publish_allowed": allowed}).encode())


# ------------------------------------------------------------------ 26.1


def test_audience_rules():
    assert audience_for("assessments/s01/solutions/a.py") == "instructor"
    assert audience_for("qa/report.json") == "instructor"
    assert audience_for("videos/s01e01.edl.json") == "instructor"
    assert audience_for("spec/design.md") == "instructor"
    assert audience_for("spec/course.json") == "learner"
    assert audience_for("videos/s01e01.mp4") == "learner"
    assert audience_for("research/x.json") is None


def test_package_excludes_solutions_from_learner(storage):
    result = CoursePackager(storage).package(SLUG, draft=False)
    learner_keys = storage.list(f"{result.prefix}/learner")
    assert learner_keys and not any("solution" in k for k in learner_keys)
    assert not any("solution" in f["path"] for f in result.manifest["files"])
    assert storage.exists(f"{result.prefix}/instructor/assessments/s01/solutions/answer.py")
    assert result.manifest["instructor_files"] == len(result.instructor_files) >= 1


def test_manifest_sha256_matches_packaged_bytes(storage):
    result = CoursePackager(storage).package(SLUG, draft=False)
    for entry in result.manifest["files"] + result.instructor_files:
        data = storage.read_bytes(f"{result.prefix}/{entry['path']}")
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()
        assert entry["bytes"] == len(data)
    lessons = result.manifest["seasons"][0]["lessons"]
    assert lessons[0]["video"] == "learner/videos/s01e01.mp4" and lessons[0]["video_seconds"] == 60.0
    assert "s01e02: no lesson video" in result.manifest["review_flags"]


def test_trailer_plan_uses_first_content_shot(storage):
    result = CoursePackager(storage).package(SLUG, draft=False)
    plan = json.loads(storage.read_bytes(f"{result.prefix}/trailer.json"))
    assert plan["segments"] == [{
        "lesson_id": "s01e01", "source": "learner/videos/s01e01.mp4",
        "start_seconds": 3.0, "duration_seconds": 6.0, "heading": "Containers",
    }]
    assert plan["render"]["status"] == "planned"


def test_landing_html_escapes_text(storage):
    result = CoursePackager(storage).package(SLUG, draft=True)
    page = storage.read_bytes(f"{result.prefix}/landing.html").decode()
    assert EVIL not in page and "&lt;script&gt;" in page
    assert "Run containers &amp; images" in page
    hostile = {"title": "t", "seasons": [], "brand": {"colors": {"primary": "red;}</style><script>"},
                                                         "fonts": {"body": "x;}</style>"}}}
    html_out = render_landing_html(hostile)
    assert "</style><script>" not in html_out and "x;}</style>" not in html_out


# ------------------------------------------------------------------ 26.2


def test_signed_url_verify_expiry_and_tamper():
    signer = SignedUrlSigner(KEY, base="/files", ttl_seconds=60)
    url = signer.sign("published/docker/v1/learner/a b.mp4", now=1000)
    assert signer.verify(url, now=1059) == "published/docker/v1/learner/a b.mp4"
    with pytest.raises(SignatureError, match="expired"):
        signer.verify(url, now=1060)
    with pytest.raises(SignatureError, match="signature"):
        signer.verify(url.replace("learner", "instructor"), now=1000)
    with pytest.raises(SignatureError, match="signature"):
        signer.verify(url.replace("expires=1060", "expires=9999"), now=1000)
    with pytest.raises(SignatureError):
        SignedUrlSigner(b"x" * 32).verify(url, now=1000)


def test_upload_is_idempotent_and_adds_urls(storage, tmp_path):
    target = LocalFileStorage(tmp_path / "target")
    signer = SignedUrlSigner(KEY)
    CoursePackager(storage).package(SLUG, draft=False)
    first = PackageUploader(storage, target, signer).upload(SLUG)
    assert first.uploaded and not first.skipped
    assert target.exists(f"{first.target_prefix}/learner/videos/s01e01.mp4")
    assert set(first.manifest["urls"]) == {f["path"] for f in first.manifest["files"]}
    assert signer.verify(first.landing_url) == f"{first.target_prefix}/landing.html"
    assert not any("solution" in p for p in first.manifest["urls"])

    CoursePackager(storage).package(SLUG, draft=False)  # same content -> same version
    second = PackageUploader(storage, target, signer).upload(SLUG)
    assert second.version == first.version
    assert set(second.skipped) == set(first.uploaded) and not second.uploaded


# ------------------------------------------------------------------ 26.3


async def test_publisher_refuses_when_gate_closed(storage, tmp_path):
    _gate(storage, False)
    publisher = Publisher(storage, SignedUrlSigner(KEY), target=LocalFileStorage(tmp_path / "t"))
    with pytest.raises(PublishRefusedError, match="publish_allowed"):
        await publisher.publish(SLUG)
    assert not storage.list(f"courses/{SLUG}/package")


async def test_publisher_force_draft_marks_draft(storage, tmp_path):
    _gate(storage, False)
    result = await Publisher(storage, SignedUrlSigner(KEY), target=LocalFileStorage(tmp_path / "t")).publish(
        SLUG, force_draft=True
    )
    assert result.draft and result.package.manifest["status"] == "draft"
    summary = storage.read_bytes(result.summary_key).decode()
    assert "DRAFT" in summary and "QA gate not passed" in summary


async def test_publisher_publishes_and_sends_signed_webhook(storage, tmp_path):
    _gate(storage, True)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    secret = b"webhook-secret"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        notifier = WebhookNotifier("https://93.184.216.34/hook", secret=secret, client=client)
        result = await Publisher(storage, SignedUrlSigner(KEY), target=LocalFileStorage(tmp_path / "t"),
                                 notifier=notifier).publish(SLUG)
    assert result.notified and not result.draft
    (req,) = seen
    body = req.content
    assert json.loads(body)["event"] == "course.published"
    assert req.headers[SIGNATURE_HEADER] == webhook_signature(secret, req.headers[TIMESTAMP_HEADER], body)


async def test_webhook_ssrf_guard_blocks_private_hosts():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be reached
        raise AssertionError("request should have been blocked")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(UnsafeURLError):
            await WebhookNotifier("http://127.0.0.1:8080/hook", client=client).notify({"event": "x"})
