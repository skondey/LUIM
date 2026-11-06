"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.23).

``PATCH /api/courses/{slug}`` keeps editing metadata exactly as today: only the fields sent
change, every other stored key keeps its value, and an invalid edit changes nothing.

Observed on the unfixed code (read, not run), ``ddi_ai/api/routers/courses.py``:

* ``CourseUpdateRequest`` (``extra="forbid"``) strips ``title``/``subtitle``/``description``,
  refuses an empty body, an empty title and clearing ``level``/``language`` (422).
* ``_update_course``: ``title``/``level``/``language`` are merged into the stored
  ``course.json`` (``{**raw, **changes, "updated_at": now}``, re-validated as ``Course``);
  ``subtitle``/``description`` go to ``spec/course_meta.json`` as ``value or None``, merged
  over the stored keys. A file whose fields were not sent is not rewritten (same bytes).
* The answer is ``slug, title, subtitle, description, level, language, program_name, updated_at``.

The fix adds an Audit_Log entry for this edit (C8, 2.33); these tests neither require nor
forbid it (``app.state.course_audit`` is set so the fixed route can write one). The caller
is the course owner (``run.params["owner_id"]`` of the course's run), so an owner check
added by the fix does not change the outcome.

Offline: in-memory users and runs, local file storage (tests/unit/api_helpers.py).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import SLUG, make_course  # noqa: E402

COURSE_KEY = f"courses/{SLUG}/spec/course.json"
META_KEY = f"courses/{SLUG}/spec/course_meta.json"
PAST = datetime(2024, 1, 1, 9, 0, tzinfo=UTC)
COURSE_FIELDS = ("title", "level", "language")
META_FIELDS = ("subtitle", "description")
STORED_META = {"subtitle": "Old subtitle", "description": "Old description", "hero_image": "promo/hero.png"}

text = st.text(st.characters(exclude_categories=("Cs", "Cc")), max_size=80)
bodies = st.fixed_dictionaries(
    {},
    optional={
        "title": text.filter(lambda s: bool(s.strip())),
        "subtitle": st.none() | st.just("") | text,
        "description": st.none() | st.just("") | text,
        "level": st.sampled_from(["beginner", "intermediate", "advanced"]),
        "language": st.sampled_from(["en", "fr", "de", "es", "nld", "pt-BR", "en-GB", "zh-Hans"]),
    },
).filter(bool)


class World:
    def __init__(self, tmp_path) -> None:
        self.env = build_env(tmp_path, inline=False)
        self.env.client.app.state.course_audit = InMemoryAuditStore().append
        self.owner = self.env.add_user("owner@example.com", "lecturer")
        now = utc_now()
        run = GenerationRun(
            id=uuid.uuid4(), program_name="Docker", mode="auto", phase="deliver", status="completed",
            params={"owner_id": self.owner}, started_at=now, finished_at=now, created_at=now, updated_at=now,
        )  # fmt: skip
        self.env.state.save(run, {"spec": {"placeholder": False, "course_slug": SLUG},
                                  "execute": {"placeholder": False, "course_slug": SLUG}})  # fmt: skip
        course = make_course().model_copy(update={"created_at": PAST, "updated_at": PAST})
        self.course_bytes = course.to_json().encode()

    def reset(self, with_meta: bool) -> None:
        storage = self.env.storage
        storage.save(COURSE_KEY, self.course_bytes)
        if with_meta:
            storage.save(META_KEY, json.dumps(STORED_META, indent=2).encode())
        elif storage.exists(META_KEY):
            storage.delete(META_KEY)

    def read(self, key: str) -> bytes | None:
        return self.env.storage.read_bytes(key) if self.env.storage.exists(key) else None

    def patch(self, body: dict[str, Any]):
        return self.env.client.patch(f"/api/courses/{SLUG}", json=body, headers=self.env.auth(self.owner))


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


def _clean(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def test_valid_metadata_edits_change_only_the_fields_sent(world):
    """**Validates: Requirements 3.23** (Property 2)."""

    @settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(body=bodies, with_meta=st.booleans())
    def check(body: dict[str, Any], with_meta: bool) -> None:
        world.reset(with_meta)
        course_before = world.read(COURSE_KEY)
        meta_before = world.read(META_KEY)

        r = world.patch(body)

        assert r.status_code == 200, r.text
        course_changes = {k: _clean(v) for k, v in body.items() if k in COURSE_FIELDS}
        meta_changes = {k: (_clean(v) or None) for k, v in body.items() if k in META_FIELDS}

        course_after = world.read(COURSE_KEY)
        if course_changes:
            raw_before, raw_after = json.loads(course_before), json.loads(course_after)
            assert raw_after == {**raw_before, **course_changes, "updated_at": raw_after["updated_at"]}
            assert datetime.fromisoformat(raw_after["updated_at"]) > PAST
        else:
            assert course_after == course_before  # not rewritten

        meta_after = world.read(META_KEY)
        if meta_changes:
            stored = json.loads(meta_before) if meta_before is not None else {}
            assert json.loads(meta_after) == {**stored, **meta_changes}
        else:
            assert meta_after == meta_before  # not rewritten (or still absent)

        answer = r.json()
        course = json.loads(course_after)
        meta = json.loads(meta_after) if meta_after is not None else {}
        expected = {
            "slug": SLUG, "title": course["title"], "level": course["level"], "language": course["language"],
            "program_name": course["program_name"], "subtitle": meta.get("subtitle"),
            "description": meta.get("description"),
        }  # fmt: skip
        assert {k: answer.get(k) for k in expected} == expected

    check()


INVALID_BODIES = [
    {},
    {"title": ""},
    {"title": "   "},
    {"title": "x" * 501},
    {"level": None},
    {"level": "expert"},
    {"language": None},
    {"language": "EN"},
    {"subtitle": "x" * 301},
    {"status": "published"},
    {"seasons": []},
    {"title": "New title", "slug": "other-course"},
]


@pytest.mark.parametrize("body", INVALID_BODIES, ids=[json.dumps(b)[:40] for b in INVALID_BODIES])
def test_invalid_metadata_edits_are_refused_and_change_nothing(world, body):
    """**Validates: Requirements 3.23**: rejected edits leave ``course.json`` and ``course_meta.json`` as they were."""
    world.reset(with_meta=True)
    course_before, meta_before = world.read(COURSE_KEY), world.read(META_KEY)

    r = world.patch(body)

    assert r.status_code == 422, r.text
    assert world.read(COURSE_KEY) == course_before
    assert world.read(META_KEY) == meta_before
