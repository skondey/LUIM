"""Input fingerprints for reusing paid EXECUTE / VERIFY outputs on resumed runs.

Same idea as narration (``narration_is_current``) and demos (``ShotList.fingerprint``):
an output is regenerated only when what went into it changed. A fingerprint is
the sha256 of the canonical JSON of the inputs that matter (script content,
spec / config bits, prompt version, model). Volatile keys such as
``generated_at`` are ignored so re-saving an unchanged script does not
invalidate anything.

Records live outside the packaged course folders, so they never ship::

    courses/<slug>/cache/<stage>/<item>.json   {"fingerprint", "outputs": [keys], "saved_at"}

An item is reusable when its record has the same fingerprint and every output
key still exists. ``execute.force_regenerate`` bypasses all of this.

Narration pacing (Req 1.7): the narration fingerprint also covers
``ResolvedPace.fingerprint(engine)`` (target Speaking_Rate plus the engine's own
pacing values), so a Pace_Profile change re-synthesises only narration whose
pacing inputs changed. Narration saved before pacing was recorded has no pacing
fingerprint and is treated as changed (its audio was made without pacing).
:func:`plan_resynthesis` selects the sections to redo and runs the ElevenLabs
credit-cap check (bugfix 2.19) before anything is synthesised.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ddi_ai.models.base import utc_now
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger("ddi_ai.cache.reuse")

CACHE_DIR = "cache"
# Timestamps that change on every save without changing the content.
VOLATILE_KEYS = frozenset({"generated_at", "created_at", "updated_at", "saved_at"})


def _stable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _stable(v) for k, v in value.items() if str(k) not in VOLATILE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_stable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_stable(v) for v in value)
    if hasattr(value, "model_dump"):
        return _stable(value.model_dump(mode="json"))
    return value


def fingerprint(*parts: Any) -> str:
    """sha256 hex of the canonical JSON of ``parts`` (volatile timestamp keys dropped)."""
    payload = json.dumps(_stable(list(parts)), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def route_model(llm: Any, role: str | None) -> str:
    """``provider/model`` the client would use for ``role`` ("" for fakes without routing)."""
    resolve = getattr(llm, "resolve_route", None)
    if resolve is None:
        return ""
    try:
        route = resolve(role)
        return f"{route.provider}/{route.model}"
    except Exception:  # noqa: BLE001 - fake / misconfigured client: model not part of the key
        return ""


def record_key(slug: str, stage: str, item: str) -> str:
    return f"courses/{slug}/{CACHE_DIR}/{stage}/{item}.json"


def reusable_outputs(storage: FileStorage | None, slug: str, stage: str, item: str, fp: str) -> list[str] | None:
    """The saved output keys when ``item`` was made from the same inputs and they all still exist."""
    if storage is None or not slug or not fp:
        return None
    key = record_key(slug, stage, item)
    try:
        if not storage.exists(key):
            return None
        doc = json.loads(storage.read_bytes(key).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("fingerprint") != fp:
        return None
    outputs = [str(k) for k in doc.get("outputs") or []]
    if not outputs or not all(storage.exists(k) for k in outputs):
        return None
    return outputs


def remember(storage: FileStorage | None, slug: str, stage: str, item: str, fp: str, outputs: Iterable[str]) -> None:
    """Record that ``outputs`` were made from inputs with fingerprint ``fp``."""
    if storage is None or not slug or not fp:
        return
    doc = {"fingerprint": fp, "outputs": [str(k) for k in outputs if k], "saved_at": utc_now().isoformat()}
    if not doc["outputs"]:
        return
    storage.save(record_key(slug, stage, item), (json.dumps(doc, indent=2) + "\n").encode("utf-8"))


def forget(storage: FileStorage | None, slug: str, stage: str, item: str) -> None:
    """Drop the record (the output was regenerated without a cacheable result)."""
    if storage is None or not slug:
        return
    try:
        storage.delete(record_key(slug, stage, item))
    except OSError:
        pass


def reuse_line(stage: str, reused: int, total: int) -> str:
    """``<stage>: reused N/M (no changes)``."""
    return f"{stage}: reused {reused}/{total} (no changes)"


# ------------------------------------------------------- narration pacing (Req 1.7)

# Engines billed per character; their re-synthesis counts toward the credit cap (bugfix 2.19).
PAID_ENGINES = frozenset({"elevenlabs"})


def pace_inputs(pace: Any, engine: str) -> dict[str, Any] | None:
    """``pace.fingerprint(engine)``: the pacing inputs narration with ``engine`` depends on.

    ``None`` when no pace is given (legacy callers: the fingerprint is unchanged).
    """
    if pace is None:
        return None
    return dict(pace.fingerprint(engine))


def pace_fingerprint(pace: Any, engine: str) -> str | None:
    """Stable sha256 over only the pacing inputs relevant to ``engine`` (``None`` without a pace)."""
    inputs = pace_inputs(pace, engine)
    return None if inputs is None else fingerprint({"pace": inputs})


def paced_narration_fingerprint(base: str, pace: Any, engine: str) -> str:
    """Narration fingerprint ``base`` extended with the engine's pacing inputs.

    Without a pace ``base`` is returned unchanged, so narration made by callers
    that do not pass a pace keeps its existing fingerprint.
    """
    inputs = pace_inputs(pace, engine)
    if inputs is None:
        return base
    return fingerprint({"narration": base, "pace": inputs})


@dataclass(frozen=True)
class NarratedSection:
    """A section of existing narration and the pacing fingerprint it was made with."""

    section_id: str
    engine: str
    # None: made before pacing was recorded -> always treated as changed.
    pace_fingerprint: str | None
    characters: int = 0  # characters sent to the engine for this section


def narrated_sections(timing: Mapping[str, Any]) -> list[NarratedSection]:
    """Sections of a saved ``<lesson>.timing.json`` with their stored pacing fingerprints.

    A section's own ``pace_fingerprint`` wins over the lesson-level one; a
    timing file without either (pre-pacing) gives ``None`` for every section.
    """
    engine = str(timing.get("provider") or "")
    lesson_fp = timing.get("pace_fingerprint")
    chars: dict[str, int] = {}
    for row in timing.get("chunks") or []:
        if isinstance(row, Mapping):
            sid = str(row.get("section_id") or "")
            chars[sid] = chars.get(sid, 0) + int(row.get("characters") or 0)
    out: list[NarratedSection] = []
    for section in timing.get("sections") or []:
        if not isinstance(section, Mapping):
            continue
        sid = str(section.get("id") or "")
        fp = section.get("pace_fingerprint", lesson_fp)
        out.append(
            NarratedSection(
                section_id=sid,
                engine=str(section.get("engine") or engine),
                pace_fingerprint=None if fp is None else str(fp),
                characters=chars.get(sid, 0),
            )
        )
    return out


def select_resynthesis(sections: Iterable[NarratedSection], pace: Any) -> list[str]:
    """Ids of the sections whose pacing inputs for their engine differ from ``pace`` (Req 1.7).

    Order is kept. Sections without a stored pacing fingerprint are selected.
    """
    current: dict[str, str | None] = {}
    selected: list[str] = []
    for s in sections:
        key = (s.engine or "").strip().lower()
        if key not in current:
            current[key] = pace_fingerprint(pace, key)
        if s.pace_fingerprint is None or s.pace_fingerprint != current[key]:
            selected.append(s.section_id)
    return selected


class CreditCapExceeded(Exception):
    """Re-synthesis would exceed the ElevenLabs credit cap: stop and ask for approval (bugfix 2.19)."""

    def __init__(self, *, estimated_usd: Decimal, spent_usd: Decimal, cap_usd: Decimal, characters: int) -> None:
        self.estimated_usd = estimated_usd
        self.spent_usd = spent_usd
        self.cap_usd = cap_usd
        self.characters = characters
        super().__init__(
            f"re-synthesis needs about ${estimated_usd} ({characters} ElevenLabs characters); "
            f"${spent_usd} already spent of the ${cap_usd} cap. Approval is required to continue"
        )


class ElevenLabsCreditCapExceeded(CreditCapExceeded):
    """Synthesis would pass ``voice.elevenlabs.credit_cap`` (credits = characters): ask for approval (bugfix 2.19)."""

    def __init__(self, *, credits_needed: int, credits_used: int, credit_cap: int) -> None:
        self.credits_needed = credits_needed
        self.credits_used = credits_used
        self.credit_cap = credit_cap
        self.estimated_usd = Decimal(0)
        self.spent_usd = Decimal(0)
        self.cap_usd = Decimal(0)
        self.characters = credits_needed
        Exception.__init__(
            self,
            f"narration needs about {credits_needed} ElevenLabs credits; {credits_used} already used of the "
            f"{credit_cap} credit cap (voice.elevenlabs.credit_cap). Approval is required to continue: raise the "
            "cap (DDI__VOICE__ELEVENLABS__CREDIT_CAP) and resume the run",
        )


def check_credit_cap(estimated_usd: Any, spent_usd: Any = 0, cap_usd: Any = None, *, characters: int = 0) -> None:
    """Raise :class:`CreditCapExceeded` when ``spent + estimated`` would go past ``cap`` (no cap: no check)."""
    if cap_usd is None:
        return
    estimate, spent, cap = Decimal(str(estimated_usd)), Decimal(str(spent_usd or 0)), Decimal(str(cap_usd))
    if estimate > 0 and spent + estimate > cap:
        raise CreditCapExceeded(estimated_usd=estimate, spent_usd=spent, cap_usd=cap, characters=characters)


@dataclass(frozen=True)
class ResynthesisPlan:
    """Which sections to re-synthesise for the new pace and what the paid part is estimated to cost."""

    resynthesize: tuple[str, ...]
    reuse: tuple[str, ...]
    paid_characters: int
    estimated_usd: Decimal


def plan_resynthesis(
    sections: Iterable[NarratedSection],
    pace: Any,
    *,
    usd_per_1k_chars: Any = None,
    spent_usd: Any = 0,
    cap_usd: Any = None,
) -> ResynthesisPlan:
    """Select the changed sections, then check the credit cap before any synthesis.

    Raises :class:`CreditCapExceeded` when re-synthesising the selected
    ElevenLabs sections would exceed ``cap_usd``. Nothing is synthesised here,
    so on refusal the existing audio is untouched.
    """
    items = list(sections)
    changed = set(select_resynthesis(items, pace))
    redo = tuple(s.section_id for s in items if s.section_id in changed)
    keep = tuple(s.section_id for s in items if s.section_id not in changed)
    paid = sum(
        max(0, int(s.characters))
        for s in items
        if s.section_id in changed and (s.engine or "").strip().lower() in PAID_ENGINES
    )
    price = Decimal(str(usd_per_1k_chars)) if usd_per_1k_chars is not None else Decimal(0)
    estimate = Decimal(paid) / 1000 * price
    check_credit_cap(estimate, spent_usd, cap_usd, characters=paid)
    return ResynthesisPlan(resynthesize=redo, reuse=keep, paid_characters=paid, estimated_usd=estimate)


__all__ = [
    "CACHE_DIR",
    "PAID_ENGINES",
    "CreditCapExceeded",
    "ElevenLabsCreditCapExceeded",
    "NarratedSection",
    "ResynthesisPlan",
    "check_credit_cap",
    "fingerprint",
    "forget",
    "narrated_sections",
    "pace_fingerprint",
    "pace_inputs",
    "paced_narration_fingerprint",
    "plan_resynthesis",
    "record_key",
    "remember",
    "reusable_outputs",
    "reuse_line",
    "route_model",
    "select_resynthesis",
]
