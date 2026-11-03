"""Course packaging (task 26.1; Req 1.2, 1.3, 2.10).

Builds ``courses/<slug>/package/`` from the course artifacts::

    package/
      course.json            manifest: metadata, seasons/lessons, durations, learner and
                             public files with sha256, review flags, brand theme
      landing.md, landing.html
      trailer.json           highlight plan from the lesson EDLs (+ trailer.mp4 when rendered)
      learner/...            learner-facing copies of the course artifacts
      instructor/...         instructor-only material: assessment solutions, qa/, EDLs,
                             internal spec documents
      instructor/index.json  instructor file list with sha256

Instructor-only material never lands under ``learner/`` and is never listed in
``course.json`` (only counted). Instructors use ``learner/`` for everything else.

The package is rebuilt from scratch on every run. Its ``version`` defaults to a
content hash of the learner files, so unchanged content keeps the same version
and the uploader (26.2) can skip unchanged files.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

PACKAGE_DIR = "package"
MANIFEST_NAME = "course.json"
INSTRUCTOR_INDEX = "instructor/index.json"
SUMMARY_NAME = "summary.md"
MANIFEST_SCHEMA_VERSION = 1

SOURCE_DIRS = frozenset(
    {"spec", "scripts", "narration", "videos", "thumbnails", "quizzes", "assessments",
     "widgets", "sandboxes", "demos", "qa"}
)
INSTRUCTOR_ONLY_DIRS = frozenset({"qa"})
INTERNAL_SUFFIXES = (".edl.json",)
LEARNER_SPEC_FILES = frozenset({"course.json"})
SKIP_TRAILER_SECTIONS = frozenset({"title_card", "outro"})
DEFAULT_CLIP_SECONDS = 6.0
DEFAULT_TRAILER_MAX_SECONDS = 90.0

_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_LESSON_PREFIX = re.compile(r"^(s\d{2}e\d{2})")
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_CSS_FONT_UNSAFE = re.compile(r"[^A-Za-z0-9 ,'\"_-]")

# Neutral fallbacks when no brand kit is available (no invented brand facts).
NEUTRAL_COLORS = {
    "primary": "#222222",
    "accent": "#555555",
    "background": "#ffffff",
    "text": "#111111",
    "text_on_dark": "#ffffff",
}
NEUTRAL_FONT = "system-ui, sans-serif"


class PackagingError(Exception):
    """The course cannot be packaged (missing spec, bad slug, ...)."""


NARRATOR_FILE = "narration/narrator.json"  # written by the EXECUTE narration step
STOCK_VOICE_DISCLOSURE = "Narration in this course uses an AI-generated stock voice from {provider}."

# Per-lesson availability (paid-access task 18.15, Req 32.6). Lives beside the course spec so it
# survives package rebuilds; the package manifest copies it into its lesson entries.
LESSON_STATUS_FILE = "spec/lesson_status.json"
QUALITY_FAILED = "quality_failed"
QUALITY_FAILED_MESSAGE = "This lesson failed quality checks and is unavailable for playback."
_LESSON_ID = re.compile(r"^s\d{2}e\d{2}$")


def lesson_status_key(slug: str) -> str:
    return f"{course_prefix(slug)}/{LESSON_STATUS_FILE}"


def _status_doc(storage: FileStorage, slug: str) -> dict[str, Any]:
    key = lesson_status_key(slug)
    if not storage.exists(key):
        return {"lessons": {}}
    try:
        doc = json.loads(storage.read_bytes(key).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, FileNotFoundError):
        logger.warning("unreadable %s: treated as no lesson flags", key)
        return {"lessons": {}}
    if not isinstance(doc, dict) or not isinstance(doc.get("lessons"), dict):
        logger.warning("malformed %s: treated as no lesson flags", key)
        return {"lessons": {}}
    return doc


def read_lesson_status(storage: FileStorage, slug: str) -> dict[str, dict[str, Any]]:
    """``{lesson_id: record}`` of the course's lessons marked ``quality_failed`` (Req 32.6)."""
    lessons = _status_doc(storage, slug)["lessons"]
    return {
        str(lid): dict(rec) for lid, rec in lessons.items()
        if isinstance(rec, dict) and rec.get("status") == QUALITY_FAILED
    }


def mark_lesson_quality_failed(
    storage: FileStorage,
    slug: str,
    lesson_id: str,
    *,
    outcome: str,
    failing_beats: Sequence[str] = (),
) -> dict[str, Any]:
    """Mark a lesson ``quality_failed`` (Req 32.6): in the status file and, when built, the package manifest.

    The lesson stays out of the learner package on the next build; the course's
    other lessons are untouched. Returns the stored record.
    """
    if not isinstance(lesson_id, str) or not _LESSON_ID.fullmatch(lesson_id):
        raise PackagingError(f"invalid lesson id: {lesson_id!r}")
    record = {
        "status": QUALITY_FAILED,
        "available": False,
        "outcome": str(outcome),
        "failing_beats": [str(b) for b in failing_beats],
        "marked_at": utc_now_iso(),
    }
    doc = _status_doc(storage, slug)
    doc["lessons"][lesson_id] = record
    storage.save(lesson_status_key(slug), _dump(doc))

    manifest_key = f"{package_prefix(slug)}/{MANIFEST_NAME}"
    if storage.exists(manifest_key):
        try:
            manifest = json.loads(storage.read_bytes(manifest_key).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            logger.warning("%s unreadable: lesson %s flagged in %s only", manifest_key, lesson_id, LESSON_STATUS_FILE)
            return record
        if isinstance(manifest, dict):
            for season in manifest.get("seasons") or []:
                lessons = season.get("lessons") if isinstance(season, dict) else None
                for lesson in lessons if isinstance(lessons, list) else []:
                    if isinstance(lesson, dict) and lesson.get("id") == lesson_id:
                        lesson.update(status=QUALITY_FAILED, available=False, video=None)
            flag = f"{lesson_id}: failed quality checks ({outcome}); not published"
            flags = manifest.setdefault("review_flags", [])
            if isinstance(flags, list) and flag not in flags:
                flags.append(flag)
            storage.save(manifest_key, _dump(manifest))
    return record


def clear_lesson_status(storage: FileStorage, slug: str, lesson_id: str) -> bool:
    """Drop a lesson's ``quality_failed`` mark (it passed later); the next package build publishes it."""
    doc = _status_doc(storage, slug)
    if lesson_id not in doc["lessons"]:
        return False
    del doc["lessons"][lesson_id]
    storage.save(lesson_status_key(slug), _dump(doc))
    return True


def narrator_block(storage: FileStorage, base: str) -> dict[str, Any] | None:
    """Narrator credit for the manifest, e.g. ``{"kind": "stock", "provider": "elevenlabs",
    "voice_id": ..., "synthetic": true}``. None when the course has no narration record."""
    key = f"{base}/{NARRATOR_FILE}"
    if not storage.exists(key):
        return None
    try:
        doc = json.loads(storage.read_bytes(key).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.warning("%s is not valid JSON; narrator credit omitted", key)
        return None
    if not isinstance(doc, dict) or doc.get("kind") not in ("stock", "profile"):
        return None
    if doc["kind"] == "stock":
        block = {
            "kind": "stock",
            "provider": doc.get("provider"),
            "voice_id": doc.get("voice_id"),
            "label": doc.get("label"),
            "synthetic": True,
        }
        if doc.get("licence"):  # e.g. Piper voice-model licence note
            block["licence"] = doc["licence"]
        return block
    return {"kind": "profile", "name": doc.get("name"), "version": doc.get("version"), "synthetic": True}


# ------------------------------------------------------------------ helpers


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def course_prefix(slug: str) -> str:
    if not isinstance(slug, str) or not _SLUG.match(slug):
        raise PackagingError(f"invalid course slug: {slug!r}")
    return f"courses/{slug}"


def package_prefix(slug: str) -> str:
    return f"{course_prefix(slug)}/{PACKAGE_DIR}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_key(storage: FileStorage, key: str, chunk: int = 1 << 20) -> str:
    """Streamed sha256 of a stored object."""
    digest = hashlib.sha256()
    with storage.open(key) as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def audience_for(rel: str) -> str | None:
    """Audience of a path relative to ``courses/<slug>/``.

    ``"learner"``, ``"instructor"`` (instructor-only) or ``None`` (not packaged).
    Any path segment mentioning "solution" or "instructor" is instructor-only.
    """
    parts = PurePosixPath(rel).parts
    if len(parts) < 2 or parts[0] not in SOURCE_DIRS:
        return None
    lowered = [p.lower() for p in parts]
    if parts[0] in INSTRUCTOR_ONLY_DIRS or any("solution" in p or "instructor" in p for p in lowered):
        return "instructor"
    if rel.lower().endswith(INTERNAL_SUFFIXES):
        return "instructor"
    if parts[0] == "spec" and parts[-1] not in LEARNER_SPEC_FILES:
        return "instructor"
    return "learner"


def lesson_id_of(path: str) -> str | None:
    m = _LESSON_PREFIX.match(PurePosixPath(path).name)
    return m.group(1) if m else None


def _safe_hex(value: Any, default: str) -> str:
    return value if isinstance(value, str) and _HEX.match(value) else default


def _safe_font(value: Any) -> str:
    cleaned = _CSS_FONT_UNSAFE.sub("", value).strip() if isinstance(value, str) else ""
    return cleaned or NEUTRAL_FONT


def _outcome_text(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, Mapping):
        for k in ("statement", "text", "description", "title"):
            if isinstance(item.get(k), str) and item[k].strip():
                return item[k]
    return ""


def _minutes(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


# -------------------------------------------------------------------- brand


def brand_block(kit: Any, course: Mapping[str, Any]) -> dict[str, Any] | None:
    """Brand identity + subject theme from ``ddi_ai.brand.kit`` (None without a kit)."""
    if kit is None:
        return None
    from ddi_ai.brand.kit import theme_for

    try:
        theme = theme_for(kit, course.get("domain"), course.get("program_name"))
        theme_info = {
            "name": theme.name,
            "accent": theme.accent,
            "accent_2": theme.accent_2,
            "background": theme.background,
        }
    except Exception as exc:  # noqa: BLE001 - theme is optional decoration
        logger.warning("brand theme unavailable: %s", exc)
        theme_info = None
    return {
        "name": kit.name,
        "tagline": kit.tagline,
        "website": kit.website,
        "colors": kit.colors.model_dump(),
        "fonts": {"headings": kit.fonts.headings.css_stack, "body": kit.fonts.body.css_stack},
        "theme": theme_info,
    }


# ------------------------------------------------------------------ landing


def render_landing_markdown(manifest: Mapping[str, Any]) -> str:
    lines = [f"# {manifest['title']}", ""]
    if manifest.get("draft"):
        lines += ["> Draft: this course has not passed QA review yet.", ""]
    meta = [str(manifest[k]) for k in ("level", "audience") if manifest.get(k)]
    if meta:
        lines += [" | ".join(meta), ""]
    total = manifest.get("duration_minutes", 0)
    lines += [f"{len(manifest.get('seasons', []))} seasons, {total} minutes of lessons.", ""]
    outcomes = [o for o in manifest.get("learning_outcomes", []) if o]
    if outcomes:
        lines += ["## What you will learn", ""] + [f"- {o}" for o in outcomes] + [""]
    for season in manifest.get("seasons", []):
        lines += [f"## Season {season['number']}: {season['title']}", ""]
        for lesson in season.get("lessons", []):
            lines.append(f"1. {lesson['title']} ({lesson['duration_minutes']} min)")
        lines.append("")
    if manifest.get("synthetic_voice_disclosure"):
        lines += [f"_{manifest['synthetic_voice_disclosure']}_", ""]
    brand = manifest.get("brand") or {}
    if brand.get("name"):
        lines += [f"{brand['name']}" + (f": {brand['tagline']}" if brand.get("tagline") else ""), ""]
    return "\n".join(lines).rstrip() + "\n"


def render_landing_html(manifest: Mapping[str, Any], *, cover: str | None = None, trailer: str | None = None) -> str:
    """Accessible landing page. All text is ``html.escape``d; CSS values are whitelisted."""
    e = html.escape
    brand = manifest.get("brand") or {}
    colors = {k: _safe_hex((brand.get("colors") or {}).get(k), v) for k, v in NEUTRAL_COLORS.items()}
    fonts = brand.get("fonts") or {}
    heading_font, body_font = _safe_font(fonts.get("headings")), _safe_font(fonts.get("body"))
    title = str(manifest.get("title", ""))
    parts: list[str] = [
        "<!doctype html>",
        f'<html lang="{e(str(manifest.get("language") or "en"))}">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{e(title)}</title>",
        "<style>",
        f"body{{margin:0;font-family:{body_font};color:{colors['text']};background:{colors['background']};line-height:1.5}}",
        f"header{{background:{colors['primary']};color:{colors['text_on_dark']};padding:2rem}}",
        f"h1,h2{{font-family:{heading_font}}}",
        f"h2{{border-bottom:3px solid {colors['accent']};padding-bottom:.25rem}}",
        "main{max-width:60rem;margin:0 auto;padding:1rem 2rem}",
        "img,video{max-width:100%;height:auto}",
        ".draft{border:2px solid currentColor;padding:.5rem 1rem}",
        "</style>",
        "</head>",
        "<body>",
        "<header>",
    ]
    if brand.get("name"):
        parts.append(f'<p class="brand">{e(str(brand["name"]))}</p>')
    parts.append(f"<h1>{e(title)}</h1>")
    meta = [str(manifest[k]) for k in ("level", "audience") if manifest.get(k)]
    if meta:
        parts.append(f"<p>{e(' | '.join(meta))}</p>")
    parts += ["</header>", "<main>"]
    if manifest.get("draft"):
        parts.append('<p class="draft" role="status">Draft: this course has not passed QA review yet.</p>')
    if cover:
        parts.append(f'<img src="{e(cover)}" alt="{e(title)} course cover">')
    if trailer:
        parts.append(f'<video controls preload="none" src="{e(trailer)}" aria-label="{e(title)} trailer"></video>')
    seasons = manifest.get("seasons", [])
    parts.append(f"<p>{len(seasons)} seasons, {int(manifest.get('duration_minutes', 0))} minutes of lessons.</p>")
    outcomes = [o for o in manifest.get("learning_outcomes", []) if o]
    if outcomes:
        parts += ["<h2>What you will learn</h2>", "<ul>"] + [f"<li>{e(str(o))}</li>" for o in outcomes] + ["</ul>"]
    for season in seasons:
        parts.append(f"<section><h2>Season {int(season['number'])}: {e(str(season['title']))}</h2><ol>")
        for lesson in season.get("lessons", []):
            parts.append(f"<li>{e(str(lesson['title']))} ({int(lesson['duration_minutes'])} min)</li>")
        parts.append("</ol></section>")
    if manifest.get("synthetic_voice_disclosure"):
        parts.append(f"<p><small>{e(str(manifest['synthetic_voice_disclosure']))}</small></p>")
    parts.append("</main>")
    footer: list[str] = []
    if brand.get("tagline"):
        footer.append(e(str(brand["tagline"])))
    website = brand.get("website")
    if isinstance(website, str) and website.startswith(("https://", "http://")):
        footer.append(f'<a href="{e(website)}">{e(website)}</a>')
    if footer:
        parts.append(f"<footer><p>{' '.join(footer)}</p></footer>")
    parts += ["</body>", "</html>"]
    return "\n".join(parts) + "\n"


# ------------------------------------------------------------------ trailer


def plan_trailer(
    slug: str,
    lesson_order: Sequence[str],
    edls: Mapping[str, Mapping[str, Any]],
    videos: Mapping[str, str],
    *,
    clip_seconds: float = DEFAULT_CLIP_SECONDS,
    max_seconds: float = DEFAULT_TRAILER_MAX_SECONDS,
) -> dict[str, Any]:
    """One highlight per lesson: the first content shot of each EDL, capped in length.

    ``videos`` maps lesson id -> package-relative mp4 path.
    """
    segments: list[dict[str, Any]] = []
    total = 0.0
    for lid in lesson_order:
        edl, source = edls.get(lid), videos.get(lid)
        if not edl or not source:
            continue
        try:
            fps = float(edl.get("fps") or 30) or 30.0
        except (TypeError, ValueError):
            fps = 30.0
        entry = next(
            (x for x in edl.get("entries", [])
             if isinstance(x, Mapping) and x.get("section") not in SKIP_TRAILER_SECTIONS and _minutes(x.get("frames")) > 0),
            None,
        )
        if entry is None:
            continue
        remaining = max_seconds - total
        duration = min(_minutes(entry["frames"]) / fps, clip_seconds, remaining)
        if duration < 1.0:
            break
        start = _minutes(entry.get("start_frame")) / fps
        segments.append({
            "lesson_id": lid,
            "source": source,
            "start_seconds": round(start, 3),
            "duration_seconds": round(duration, 3),
            "heading": str(entry.get("heading") or entry.get("section") or ""),
        })
        total += duration
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "course_slug": slug,
        "segments": segments,
        "total_seconds": round(total, 3),
        "output": "trailer.mp4",
        "render": {"status": "planned", "note": "plan only; render with --render-trailer (needs ffmpeg)"},
    }


def trailer_command(ffmpeg: str, inputs: Sequence[tuple[str, float, float]], out: str) -> list[str]:
    """FFmpeg argv concatenating ``(path, start, duration)`` cuts (video + audio)."""
    argv = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    for path, start, duration in inputs:
        argv += ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", path]
    graph = "".join(f"[{i}:v][{i}:a]" for i in range(len(inputs))) + f"concat=n={len(inputs)}:v=1:a=1[v][a]"
    return argv + [
        "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", out,
    ]


def render_trailer(storage: FileStorage, pkg_prefix: str, plan: Mapping[str, Any], runner: Any) -> bytes | None:
    """Cut and concat the planned highlights with ``FFmpegRunner``. None on dry run."""
    segments = plan.get("segments") or []
    if not segments:
        return None
    with tempfile.TemporaryDirectory(prefix="ddi-trailer-") as tmp:
        inputs: list[tuple[str, float, float]] = []
        for i, seg in enumerate(segments):
            local = Path(tmp) / f"in{i}.mp4"
            with storage.open(f"{pkg_prefix}/{seg['source']}") as src, open(local, "wb") as dst:
                shutil.copyfileobj(src, dst)
            inputs.append((str(local), float(seg["start_seconds"]), float(seg["duration_seconds"])))
        out = Path(tmp) / "trailer.mp4"
        runner.run(trailer_command(runner.ffmpeg, inputs, str(out)))
        if getattr(runner, "dry_run", False):
            return None
        return out.read_bytes()


# ----------------------------------------------------------------- packager


@dataclass
class PackageResult:
    slug: str
    prefix: str  # courses/<slug>/package
    version: str
    manifest: dict[str, Any]
    instructor_files: list[dict[str, Any]]
    keys: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class CoursePackager:
    """Copies course artifacts into ``courses/<slug>/package/`` and writes the manifest."""

    def __init__(
        self,
        storage: FileStorage,
        kit: Any = None,
        *,
        clip_seconds: float = DEFAULT_CLIP_SECONDS,
        trailer_max_seconds: float = DEFAULT_TRAILER_MAX_SECONDS,
    ) -> None:
        self.storage = storage
        self.kit = kit
        self.clip_seconds = clip_seconds
        self.trailer_max_seconds = trailer_max_seconds

    def _save(self, key: str, data: bytes, keys: list[str]) -> None:
        keys.append(self.storage.save(key, data))

    def package(
        self,
        slug: str,
        *,
        version: str | None = None,
        draft: bool = True,
        review_flags: Sequence[str] = (),
        render: bool = False,
        runner: Any = None,
    ) -> PackageResult:
        base = course_prefix(slug)
        pkg = package_prefix(slug)
        spec_key = f"{base}/spec/course.json"
        if not self.storage.exists(spec_key):
            raise PackagingError(f"{spec_key} not found; run the SPEC phase first")
        try:
            course = json.loads(self.storage.read_bytes(spec_key).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PackagingError(f"{spec_key} is not valid JSON: {exc}") from exc
        if not isinstance(course, dict):
            raise PackagingError(f"{spec_key} must hold a JSON object")

        for old in self.storage.list(pkg):  # rebuild from scratch: no stale files
            self.storage.delete(old)

        keys: list[str] = []
        warnings: list[str] = []
        flags: list[str] = list(review_flags)
        learner: list[dict[str, Any]] = []
        instructor: list[dict[str, Any]] = []
        edls: dict[str, dict[str, Any]] = {}
        failed = read_lesson_status(self.storage, slug)  # quality_failed lessons stay unpublished (Req 32.6)

        for key in self.storage.list(base):
            rel = key[len(base) + 1:]
            if rel.startswith(f"{PACKAGE_DIR}/"):
                continue
            audience = audience_for(rel)
            if audience is None:
                continue
            if audience == "learner" and lesson_id_of(rel) in failed:
                continue
            path = f"{audience}/{rel}"
            digest = sha256_key(self.storage, key)
            with self.storage.open(key) as fh:
                keys.append(self.storage.save(f"{pkg}/{path}", fh))
            entry: dict[str, Any] = {
                "path": path, "audience": audience, "sha256": digest, "bytes": _size(self.storage, f"{pkg}/{path}"),
            }
            lid = lesson_id_of(rel)
            if lid:
                entry["lesson_id"] = lid
            (learner if audience == "learner" else instructor).append(entry)
            if rel.startswith("videos/") and rel.endswith(".edl.json") and lid:
                try:
                    edls[lid] = json.loads(self.storage.read_bytes(key).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    warnings.append(f"{rel}: unreadable EDL, skipped for trailer/durations")

        if version is None:
            listing = "\n".join(f"{f['path']}:{f['sha256']}" for f in sorted(learner, key=lambda f: f["path"]))
            version = "v-" + sha256_bytes(listing.encode("utf-8"))[:12]

        videos = {f["lesson_id"]: f["path"] for f in learner
                  if f.get("lesson_id") and f["path"].startswith("learner/videos/") and f["path"].endswith(".mp4")}
        seasons, lesson_order = self._seasons(course, learner, edls, videos, flags, failed)
        for lid in lesson_order:
            for w in (edls.get(lid) or {}).get("warnings") or []:
                flags.append(f"{lid}: {w}")
        if draft:
            flags.insert(0, "published as draft: QA gate not passed or draft forced")

        brand = brand_block(self.kit, course)
        if brand is None:
            warnings.append("brand kit unavailable: landing page uses neutral colors and no brand name")

        trailer = plan_trailer(slug, lesson_order, edls, videos,
                               clip_seconds=self.clip_seconds, max_seconds=self.trailer_max_seconds)
        public: list[dict[str, Any]] = []
        trailer_path: str | None = None
        if render and trailer["segments"]:
            from ddi_ai.video_pipeline.ffmpeg import FFmpegError, FFmpegRunner

            try:
                runner = runner or FFmpegRunner.create()
                data = render_trailer(self.storage, pkg, trailer, runner)
                if data is not None:
                    self._save(f"{pkg}/trailer.mp4", data, keys)
                    public.append(_public_entry("trailer.mp4", data))
                    trailer_path = "trailer.mp4"
                    trailer["render"] = {"status": "rendered", "note": None}
                else:
                    trailer["render"] = {"status": "dry_run", "note": "command recorded, nothing rendered"}
            except (FFmpegError, OSError) as exc:
                trailer["render"] = {"status": "failed", "note": str(exc)[:500]}
                flags.append(f"trailer render failed: {str(exc)[:200]}")
        elif not trailer["segments"]:
            trailer["render"] = {"status": "skipped", "note": "no lesson videos with EDLs to cut highlights from"}

        narrator = narrator_block(self.storage, base)
        disclosure = course.get("synthetic_voice_disclosure")
        if not disclosure and narrator and narrator.get("kind") == "stock":
            disclosure = STOCK_VOICE_DISCLOSURE.format(provider=narrator.get("provider") or "a TTS provider")

        cover = next((f["path"] for f in learner if PurePosixPath(f["path"]).name == "cover-16x9.png"), None)
        manifest: dict[str, Any] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "slug": slug,
            "version": version,
            "status": "draft" if draft else "published",
            "draft": draft,
            "generated_at": utc_now_iso(),
            "title": course.get("title") or slug,
            "program_name": course.get("program_name"),
            "level": course.get("level"),
            "language": course.get("language") or "en",
            "audience": course.get("audience"),
            "learning_outcomes": [t for t in (_outcome_text(o) for o in course.get("learning_outcomes") or []) if t],
            "synthetic_voice_disclosure": disclosure,
            # AI disclosure: who narrates (stock synthetic voice or a consented cloned voice).
            "narrator": narrator,
            "duration_minutes": sum(s["duration_minutes"] for s in seasons),
            "seasons": seasons,
            "brand": brand,
            "cover": cover,
            "landing": {"markdown": "landing.md", "html": "landing.html"},
            "trailer": {"plan": "trailer.json", "video": trailer_path, "status": trailer["render"]["status"]},
            "review_flags": flags,
            "files": [],
            "instructor_files": len(instructor),
            "urls": {},
        }
        landing_md = render_landing_markdown(manifest).encode("utf-8")
        landing_html = render_landing_html(manifest, cover=cover, trailer=trailer_path).encode("utf-8")
        trailer_json = (json.dumps(trailer, indent=2) + "\n").encode("utf-8")
        for name, data in (("landing.md", landing_md), ("landing.html", landing_html), ("trailer.json", trailer_json)):
            self._save(f"{pkg}/{name}", data, keys)
            public.append(_public_entry(name, data))
        manifest["files"] = sorted(learner + public, key=lambda f: f["path"])

        self._save(f"{pkg}/{INSTRUCTOR_INDEX}", _dump({"slug": slug, "version": version, "files": instructor}), keys)
        self._save(f"{pkg}/{MANIFEST_NAME}", _dump(manifest), keys)
        for w in warnings:
            logger.warning("package %s: %s", slug, w)
        return PackageResult(slug, pkg, version, manifest, instructor, keys, warnings)

    @staticmethod
    def _seasons(
        course: Mapping[str, Any],
        learner: Sequence[Mapping[str, Any]],
        edls: Mapping[str, Mapping[str, Any]],
        videos: Mapping[str, str],
        flags: list[str],
        failed: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        by_lesson: dict[str, list[str]] = {}
        for f in learner:
            if f.get("lesson_id"):
                by_lesson.setdefault(f["lesson_id"], []).append(f["path"])
        seasons: list[dict[str, Any]] = []
        order: list[str] = []
        for season in course.get("seasons") or []:
            lessons: list[dict[str, Any]] = []
            for lesson in season.get("lessons") or []:
                lid = str(lesson.get("id", ""))
                order.append(lid)
                edl = edls.get(lid) or {}
                video_seconds = edl.get("duration_seconds")
                lessons.append({
                    "id": lid,
                    "title": lesson.get("title") or lid,
                    "duration_minutes": _minutes(lesson.get("duration_minutes")),
                    "video_seconds": float(video_seconds) if isinstance(video_seconds, (int, float)) else None,
                    "video": videos.get(lid),
                    "assets": sorted(by_lesson.get(lid, [])),
                })
                if failed and lid in failed:
                    lessons[-1].update(status=QUALITY_FAILED, available=False)
                    flags.append(f"{lid}: failed quality checks ({failed[lid].get('outcome')}); not published")
                elif lid not in videos:
                    flags.append(f"{lid}: no lesson video")
            seasons.append({
                "number": _minutes(season.get("number")),
                "title": season.get("title") or f"Season {season.get('number')}",
                "duration_minutes": sum(x["duration_minutes"] for x in lessons),
                "lessons": lessons,
            })
        return seasons, order


def _size(storage: FileStorage, key: str) -> int:
    total = 0
    with storage.open(key) as fh:
        while block := fh.read(1 << 20):
            total += len(block)
    return total


def _public_entry(path: str, data: bytes) -> dict[str, Any]:
    return {"path": path, "audience": "public", "sha256": sha256_bytes(data), "bytes": len(data)}


def _dump(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def load_package(storage: FileStorage, slug: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(course.json manifest, instructor/index.json)`` of a built package."""
    pkg = package_prefix(slug)
    try:
        manifest = json.loads(storage.read_bytes(f"{pkg}/{MANIFEST_NAME}").decode("utf-8"))
        index = json.loads(storage.read_bytes(f"{pkg}/{INSTRUCTOR_INDEX}").decode("utf-8"))
    except FileNotFoundError as exc:
        raise PackagingError(f"package for {slug!r} not built yet: {exc}") from exc
    return manifest, index


__all__ = [
    "CoursePackager",
    "PackageResult",
    "PackagingError",
    "audience_for",
    "brand_block",
    "load_package",
    "narrator_block",
    "package_prefix",
    "plan_trailer",
    "render_landing_html",
    "render_landing_markdown",
    "render_trailer",
    "sha256_bytes",
    "sha256_key",
    "trailer_command",
]
