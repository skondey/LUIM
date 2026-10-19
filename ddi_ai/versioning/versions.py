"""Course versioning and incremental updates (task 31.5, Req 18.1 / 18.2).

Storage layout (all under ``courses/<slug>/``)::

    versions.json                    {"slug", "versions": [VersionEntry, ...]}
    changelog.md                     human-readable history, newest last
    versioning/source_hashes.json    {"<url>": {"sha256", "checked_at"}}

A :class:`VersionEntry` records the course content hash, per-lesson spec
hashes and the script fingerprints (``scripts/<id>.json`` ``lesson_fingerprint``)
at that version. :func:`plan_incremental_update` compares the current
``course.json`` and scripts with the latest entry, and (optionally) re-fetches
every cited URL with :class:`SourceMonitor`, returning the lesson ids that must
be regenerated. Fetch errors never mark a source as changed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ddi_ai.models.base import utc_now
from ddi_ai.models.course import Course, Lesson
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger("ddi_ai.versioning")

# Fields that change without the course content changing.
_VOLATILE_COURSE_FIELDS = ("id", "created_at", "updated_at", "status")


class PageFetcherLike(Protocol):
    async def fetch(self, url: str) -> Any: ...  # returns an object with ``.text``


# ------------------------------------------------------------------ keys


def versions_key(slug: str) -> str:
    return f"courses/{slug}/versions.json"


def changelog_key(slug: str) -> str:
    return f"courses/{slug}/changelog.md"


def source_hashes_key(slug: str) -> str:
    return f"courses/{slug}/versioning/source_hashes.json"


def course_key(slug: str) -> str:
    from ddi_ai.spec.documents import spec_prefix

    return f"{spec_prefix(slug)}/course.json"


def script_json_key(slug: str, lesson_id: str) -> str:
    from ddi_ai.agents.scriptwriter import script_keys

    return script_keys(slug, lesson_id)[1]


# --------------------------------------------------------------- hashing


def _sha256_json(data: Any) -> str:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def lesson_hash(lesson: Lesson) -> str:
    """Hash of the lesson *spec*; generated assets are excluded."""
    data = lesson.to_dict()
    data.pop("assets", None)
    return _sha256_json(data)


def course_content_hash(course: Course) -> str:
    data = course.to_dict()
    for name in _VOLATILE_COURSE_FIELDS:
        data.pop(name, None)
    for season in data.get("seasons") or []:
        for lesson in season.get("lessons") or []:
            lesson.pop("assets", None)
    return _sha256_json(data)


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


# ----------------------------------------------------------------- diffs


@dataclass
class CourseDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)

    @property
    def affected(self) -> list[str]:
        """Lessons that need (re)generation: added + changed, in course order."""
        return _ordered(set(self.changed) | set(self.added), self._order)

    _order: list[str] = field(default_factory=list, repr=False)

    def changes(self) -> list[str]:
        out = [f"added lesson {x}" for x in self.added]
        out += [f"removed lesson {x}" for x in self.removed]
        out += [f"changed lesson {x}" for x in self.changed]
        return out


def _ordered(ids: Iterable[str], order: list[str]) -> list[str]:
    wanted = set(ids)
    return [x for x in order if x in wanted] + sorted(wanted - set(order))


def diff_lesson_hashes(old: Mapping[str, str], new: Mapping[str, str], order: list[str] | None = None) -> CourseDiff:
    order = list(order or new.keys())
    added = _ordered((k for k in new if k not in old), order)
    removed = sorted(k for k in old if k not in new)
    changed = _ordered((k for k in new if k in old and old[k] != new[k]), order)
    return CourseDiff(added, removed, changed, order)


def lesson_hashes(course: Course) -> dict[str, str]:
    return {lesson.id: lesson_hash(lesson) for lesson in course.lessons}


def diff_courses(old: Course, new: Course) -> CourseDiff:
    """Lesson-level diff of two course specs (assets ignored)."""
    return diff_lesson_hashes(lesson_hashes(old), lesson_hashes(new), [x.id for x in new.lessons])


def script_fingerprints(storage: FileStorage, slug: str, lesson_ids: Iterable[str]) -> dict[str, str]:
    """``lesson_fingerprint`` of each existing ``scripts/<id>.json`` (missing scripts omitted)."""
    out: dict[str, str] = {}
    for lid in lesson_ids:
        doc = _read_json(storage, script_json_key(slug, lid))
        if isinstance(doc, dict) and doc.get("lesson_fingerprint"):
            out[lid] = str(doc["lesson_fingerprint"])
    return out


def cited_urls(storage: FileStorage, slug: str, lesson_ids: Iterable[str]) -> dict[str, list[str]]:
    """``url -> [lesson ids citing it]`` from the script documents."""
    out: dict[str, list[str]] = {}
    for lid in lesson_ids:
        doc = _read_json(storage, script_json_key(slug, lid))
        if not isinstance(doc, dict):
            continue
        for cite in doc.get("citations") or []:
            url = str(cite.get("url") or "").strip() if isinstance(cite, Mapping) else ""
            if url and lid not in out.setdefault(url, []):
                out[url].append(lid)
    return out


# ------------------------------------------------------------- versions


@dataclass
class VersionEntry:
    version: int
    content_hash: str
    created_at: str
    changes: list[str] = field(default_factory=list)
    lesson_hashes: dict[str, str] = field(default_factory=dict)
    lesson_fingerprints: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VersionEntry:
        return cls(
            version=int(data["version"]),
            content_hash=str(data["content_hash"]),
            created_at=str(data.get("created_at") or ""),
            changes=[str(c) for c in data.get("changes") or []],
            lesson_hashes={str(k): str(v) for k, v in (data.get("lesson_hashes") or {}).items()},
            lesson_fingerprints={str(k): str(v) for k, v in (data.get("lesson_fingerprints") or {}).items()},
        )


def _read_json(storage: FileStorage, key: str) -> Any:
    if not storage.exists(key):
        return None
    try:
        return json.loads(storage.read_bytes(key))
    except (ValueError, OSError) as exc:
        logger.warning("ignoring unreadable %s: %s", key, exc)
        return None


def _write_json(storage: FileStorage, key: str, data: Any) -> None:
    storage.save(key, (json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))


def load_versions(storage: FileStorage, slug: str) -> list[VersionEntry]:
    doc = _read_json(storage, versions_key(slug))
    rows = doc.get("versions") if isinstance(doc, dict) else None
    out: list[VersionEntry] = []
    for row in rows or []:
        try:
            out.append(VersionEntry.from_dict(row))
        except (KeyError, TypeError, ValueError):
            logger.warning("skipping malformed version entry in %s", versions_key(slug))
    return sorted(out, key=lambda v: v.version)


def latest_version(storage: FileStorage, slug: str) -> VersionEntry | None:
    versions = load_versions(storage, slug)
    return versions[-1] if versions else None


def record_version(
    storage: FileStorage,
    course: Course,
    *,
    changes: Iterable[str] | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> VersionEntry:
    """Append a version if the content hash or script fingerprints changed; else return the latest."""
    slug = course.slug
    versions = load_versions(storage, slug)
    last = versions[-1] if versions else None
    chash = course_content_hash(course)
    hashes = lesson_hashes(course)
    fps = script_fingerprints(storage, slug, hashes)
    if last is not None and last.content_hash == chash and last.lesson_fingerprints == fps:
        return last
    if changes is None:
        if last is None:
            changes = ["initial version"]
        else:
            diff = diff_lesson_hashes(last.lesson_hashes, hashes, list(hashes))
            changes = diff.changes()
            changes += [f"script updated {lid}" for lid in hashes
                        if fps.get(lid) != last.lesson_fingerprints.get(lid) and lid not in diff.changed]
            changes = changes or ["course metadata updated"]
    entry = VersionEntry(
        version=(last.version + 1) if last else 1,
        content_hash=chash,
        created_at=clock().isoformat(),
        changes=list(changes),
        lesson_hashes=hashes,
        lesson_fingerprints=fps,
    )
    versions.append(entry)
    _write_json(storage, versions_key(slug), {"slug": slug, "versions": [asdict(v) for v in versions]})
    _append_changelog(storage, course, entry)
    return entry


def _append_changelog(storage: FileStorage, course: Course, entry: VersionEntry) -> None:
    key = changelog_key(course.slug)
    old = storage.read_bytes(key).decode("utf-8") if storage.exists(key) else f"# Changelog: {course.title}\n"
    lines = [f"\n## Version {entry.version} ({entry.created_at})\n", f"\nContent hash: `{entry.content_hash[:12]}`\n\n"]
    lines += [f"- {c}\n" for c in entry.changes]
    storage.save(key, (old.rstrip("\n") + "\n" + "".join(lines)).encode("utf-8"))


# -------------------------------------------------------- source monitor


@dataclass
class SourceCheck:
    first_run: bool
    changed_urls: list[str] = field(default_factory=list)
    lessons: list[str] = field(default_factory=list)  # lessons citing a changed source
    errors: dict[str, str] = field(default_factory=dict)


class SourceMonitor:
    """Re-fetches cited URLs and compares normalized-text sha256 with stored hashes."""

    def __init__(
        self,
        storage: FileStorage,
        fetcher: PageFetcherLike | None = None,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.storage = storage
        self._fetcher = fetcher
        self.clock = clock

    @property
    def fetcher(self) -> PageFetcherLike:
        if self._fetcher is None:
            from ddi_ai.research.search import HttpPageFetcher

            self._fetcher = HttpPageFetcher()
        return self._fetcher

    async def check(self, slug: str, lesson_ids: Iterable[str]) -> SourceCheck:
        order = list(lesson_ids)
        urls = cited_urls(self.storage, slug, order)
        key = source_hashes_key(slug)
        stored = _read_json(self.storage, key)
        first_run = not isinstance(stored, dict)
        hashes: dict[str, Any] = dict(stored) if isinstance(stored, dict) else {}
        result = SourceCheck(first_run=first_run)
        now = self.clock().isoformat()
        affected: set[str] = set()
        for url in sorted(urls):
            try:
                page = await self.fetcher.fetch(url)
                digest = text_hash(str(getattr(page, "text", page) or ""))
            except Exception as exc:  # unreachable source: keep old hash, not "changed"
                result.errors[url] = f"{type(exc).__name__}: {exc}"
                continue
            prev = hashes.get(url)
            prev_hash = prev.get("sha256") if isinstance(prev, dict) else None
            if prev_hash is not None and prev_hash != digest:
                result.changed_urls.append(url)
                affected.update(urls[url])
            hashes[url] = {"sha256": digest, "checked_at": now}
        _write_json(self.storage, key, hashes)
        result.lessons = _ordered(affected, order)
        return result


# --------------------------------------------------------- incremental plan


@dataclass
class UpdatePlan:
    lessons: list[str]
    reasons: dict[str, list[str]] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    source_check: SourceCheck | None = None


async def plan_incremental_update_async(
    storage: FileStorage,
    slug: str,
    *,
    fetcher: PageFetcherLike | None = None,
    check_sources: bool = True,
) -> UpdatePlan:
    course = Course.from_json(storage.read_bytes(course_key(slug)))
    order = [x.id for x in course.lessons]
    hashes = lesson_hashes(course)
    fps = script_fingerprints(storage, slug, order)
    last = latest_version(storage, slug)
    reasons: dict[str, list[str]] = {}

    def add(lid: str, why: str) -> None:
        reasons.setdefault(lid, []).append(why)

    removed: list[str] = []
    if last is None:
        for lid in order:
            add(lid, "no recorded version")
    else:
        diff = diff_lesson_hashes(last.lesson_hashes, hashes, order)
        removed = diff.removed
        for lid in diff.added:
            add(lid, "new lesson")
        for lid in diff.changed:
            add(lid, "lesson spec changed")
        for lid in order:
            if lid not in fps:
                add(lid, "script missing")
            elif lid in last.lesson_fingerprints and fps[lid] != last.lesson_fingerprints[lid]:
                add(lid, "script fingerprint changed")
    check = None
    if check_sources:
        check = await SourceMonitor(storage, fetcher).check(slug, order)
        for lid in check.lessons:
            add(lid, "cited source changed")
    return UpdatePlan(_ordered(reasons, order), reasons, removed, check)


def plan_incremental_update(
    storage: FileStorage,
    slug: str,
    *,
    fetcher: PageFetcherLike | None = None,
    check_sources: bool = True,
) -> list[str]:
    """Lesson ids to regenerate, in course order. Not for use inside a running event loop."""
    plan = asyncio.run(plan_incremental_update_async(storage, slug, fetcher=fetcher, check_sources=check_sources))
    return plan.lessons


__all__ = [
    "CourseDiff",
    "SourceCheck",
    "SourceMonitor",
    "UpdatePlan",
    "VersionEntry",
    "changelog_key",
    "cited_urls",
    "course_content_hash",
    "diff_courses",
    "latest_version",
    "lesson_hash",
    "load_versions",
    "plan_incremental_update",
    "plan_incremental_update_async",
    "record_version",
    "script_fingerprints",
    "source_hashes_key",
    "text_hash",
    "versions_key",
]
