# Feature: luim-advisor-and-course-creation, Property 19: Credit estimate depends only on characters
"""Property 19: the ElevenLabs credit estimate depends only on narration characters.

For any narration text in the stored lesson scripts, the estimate returned by
``_voice_estimate`` (the path behind ``POST /api/courses/{slug}/voice`` before ``confirm``)
equals the character count of that narration. The estimate does not change when the
Voice_Settings in the loaded config (``voice.elevenlabs.stability``, ``similarity_boost``
and ``style``) change.

The test calls the estimate path as built. ``_voice_estimate`` never reads the Voice_Settings,
so the second part holds by construction. The test checks that by loading each config
through ``load_config`` overrides and comparing the results.

**Validates: Requirements 9.5**
"""

from __future__ import annotations

import json
import tempfile
import uuid

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.api.course_edits import ELEVENLABS, script_key  # noqa: E402
from ddi_ai.api.routers.courses import _voice_estimate  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from ddi_ai.models.voice import VoiceProfile  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from tests.unit.author_fix_helpers import SLUG, make_course  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402

COURSE = make_course()
LESSON_IDS = [lesson.id for lesson in COURSE.lessons]
UNIT = st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)
VOICE_SETTINGS = st.fixed_dictionaries({"stability": UNIT, "similarity_boost": UNIT, "style": UNIT})
# Lesson id -> the narration of each section. ``None`` is a section without narration.
SCRIPTS = st.dictionaries(
    st.sampled_from(LESSON_IDS),
    st.lists(st.one_of(st.none(), st.text(max_size=300)), max_size=5),
    max_size=8,
)


def _config(voice: dict[str, float]):
    config = load_config("test", env={}, overrides={"voice": {"elevenlabs": voice}})
    for key, value in voice.items():  # the override reached the loaded config
        assert getattr(config.voice.elevenlabs, key) == value
    return config


def _profile() -> VoiceProfile:
    owner = str(uuid.uuid4())
    return VoiceProfile(
        id=uuid.uuid4(), owner_id=owner, name="kondeysvoice", version=1, provider=ELEVENLABS,
        provider_voice_id="el-kondeysvoice-1", status="active", consent=make_consent(speaker_id=owner),
    )  # fmt: skip


@settings(max_examples=100, deadline=None)
@given(scripts=SCRIPTS, first=VOICE_SETTINGS, second=VOICE_SETTINGS)
def test_credit_estimate_equals_characters_whatever_the_voice_settings(scripts, first, second):
    # Oracle built from the drawn text, not from the function under test.
    expected = sum(len(text) for sections in scripts.values() for text in sections if text is not None)
    profile = _profile()
    base = GenerationRun(program_name="Docker", phase="execute")
    with tempfile.TemporaryDirectory() as root:
        storage = LocalFileStorage(root)
        for lesson_id, sections in scripts.items():
            doc = {"lesson_id": lesson_id, "sections": [{"narration": text} for text in sections]}
            storage.save(script_key(SLUG, lesson_id), json.dumps(doc).encode("ascii"))
        estimates = [
            _voice_estimate(storage, SLUG, COURSE, profile, _config(voice), str(uuid.uuid4()), base)
            for voice in (first, second)
        ]

    for estimate in estimates:
        assert estimate["characters"] == expected
        assert estimate["elevenlabs_credits"] == expected
