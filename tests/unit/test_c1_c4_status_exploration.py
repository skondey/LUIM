"""Bug-condition exploration status checks, spec ``author-voice-and-video-quality-fix``, defects C1-C4.

Property 1 (Bug Condition), C1-C4 part: self-enrolment by attestation activates the voice,
the live-verification route answers with a phrase or a specific error (never a generic
``Not Found``), server-side cleanup includes a high-pass filter and de-click in the
specified order, and terminal demos meet the pacing, chrome, zoom and icon rules
(bugfix.md 2.1, 2.5, 2.8, 2.13-2.16). The microphone capture constraints (2.6) are checked
in ``frontend/src/audio/useMicrophone.test.ts``.

Parts of C1-C4 were implemented before this spec (design.md "Hypothesized Root Cause",
C1-C4). A check here that PASSES on the unfixed code is recorded as "already fixed"; a
check that FAILS is a remaining defect for task 3.5 / 3.6. Do not weaken them.

Offline: fake voice provider, in-memory stores, tmp_path storage, Pillow only (no FFmpeg).
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid

import pytest

from ddi_ai.config.loader import load_config

# ------------------------------------------------------------------ C1 (2.1, 2.2, 2.5)


def _voice_env(tmp_path, mode: str = "attestation"):
    """Owner's own profile as upload approval leaves it: signed consent, no verification, samples stored."""
    pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the API")
    from fastapi.testclient import TestClient

    from ddi_ai.api.auth import AuthUser
    from ddi_ai.api.deps import VoiceRepos, get_provider, get_repos, get_storage
    from ddi_ai.api.main import create_app
    from ddi_ai.models.voice import VoiceProfile
    from ddi_ai.storage.files import LocalFileStorage
    from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore
    from ddi_ai.voice_engine.encryption import VoiceVault
    from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider, wav_bytes
    from tests.unit.api_helpers import act_as
    from tests.unit.voice_helpers import make_consent, voice_envelope

    overrides = {"voice": {"verification": {"mode": mode}}} if mode else None
    config = load_config("test", env={}, overrides=overrides)
    storage = LocalFileStorage(tmp_path / "storage")
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    provider = FakeVoiceProvider()
    profile_id = uuid.uuid4()
    stored = repos.consents.save(make_consent(verification=None))  # speaker user-1
    repos.consents.link_profile(stored.id, profile_id)
    asyncio.run(repos.profiles.create(VoiceProfile(
        id=profile_id, owner_id="user-1", name="kondeysvoice", provider="other",
        status="pending_verification", consent=repos.consents.get(stored.id).record,
    )))  # fmt: skip
    envelope = voice_envelope()
    vault = VoiceVault(storage, envelope)
    for i in range(2):
        vault.save(f"voice/profiles/{profile_id}/enrollment/{i + 1:02d}-upload-c{i:03d}.wav",
                   wav_bytes(1.0, sample_rate=16_000))  # fmt: skip
    app = create_app(config)
    app.state.voice_envelope = envelope
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    app.dependency_overrides[get_provider] = lambda: provider
    act_as(app, AuthUser(id="user-1", email="jane@example.com", role="lecturer"))
    return TestClient(app), repos, provider, profile_id


def test_c1_default_verification_mode_is_attestation():
    """2.2: without explicit configuration, self-enrolment uses attestation."""
    assert load_config("test", env={}).voice.verification.mode == "attestation"


def test_c1_attestation_clones_and_activates_own_uploaded_voice(tmp_path):
    """2.1: own upload + signed consent + attestation -> cloned once and ``active``."""
    client, repos, provider, profile_id = _voice_env(tmp_path)
    r = client.post(f"/api/voice/profiles/{profile_id}/attest", json={"confirm": True})
    assert r.status_code == 200, r.text
    profile = repos.profiles.profiles[profile_id]  # type: ignore[attr-defined]
    assert profile.status == "active" and profile.provider_voice_id
    assert sum(1 for c in provider.calls if c.method == "clone_voice") == 1


@pytest.mark.parametrize("mode", ["attestation", "live"])
def test_c1_get_phrase_never_answers_a_generic_not_found(tmp_path, mode):
    """2.5: "Get phrase" returns a phrase, or a specific actionable error, never ``Not Found``."""
    client, _, _, profile_id = _voice_env(tmp_path, mode)
    r = client.post(f"/api/voice/profiles/{profile_id}/verification/challenge")
    body = r.json()
    if r.status_code == 201:  # success: a challenge with a phrase to read
        assert str(body.get("phrase") or "").strip(), body
    else:  # failure: a specific, actionable error
        message = str(body.get("message") or body.get("detail") or "")
        assert r.status_code != 404 and message.strip().lower() not in ("", "not found"), (r.status_code, body)


# ------------------------------------------------------------------ C2 (2.8, 2.9)


def _key(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def test_c2_cleanup_chain_has_high_pass_and_de_click_in_order():
    from ddi_ai.voice_engine.preprocessing import PreprocessConfig

    names = [_key(step.name) for step in PreprocessConfig().build_steps()]
    order = ["mono", "resample", "highpass", "denoise", "declick", "trim", "vad", "normalize"]
    missing = [n for n in order if n not in names]
    assert not missing, f"cleanup steps {names} lack {missing}"
    assert [names.index(n) for n in order] == sorted(names.index(n) for n in order), names


# ------------------------------------------------------------------ C4 (2.13-2.16)

# Shape written by DemoExecutor: prompt, one event per typed char, Enter, real output, prompt.
_EVENTS = [
    [0.0, "o", "$ "],
    [0.5, "o", "l"],
    [0.535, "o", "s"],
    [0.57, "o", "\r\n"],
    [0.8, "o", "\x1b[34ma.txt\x1b[0m\r\nb.txt\r\n"],
    [1.2, "o", "$ "],
]
CAST = "\n".join([json.dumps({"version": 2, "width": 100, "height": 30, "timestamp": 0}), *map(json.dumps, _EVENTS)])
OLD_SECONDS_PER_CHAR = 0.035  # bugfix.md 1.9: about 35 ms per character before the fix


@pytest.fixture(scope="module")
def demo_config():
    return load_config("test", env={}).video.demo


@pytest.fixture(scope="module")
def style():
    from ddi_ai.brand.kit import load_brand_kit
    from ddi_ai.video_pipeline.slides import SlideStyle

    return SlideStyle.from_kit(load_brand_kit(), domain="software")


def test_c4_default_typing_is_slower_with_pauses_after_command_and_output(demo_config):
    """2.14: configurable characters per second, slower than before, with pauses."""
    from ddi_ai.video_pipeline.demo_render import DemoPacing, retime_cast

    pacing = DemoPacing.from_config(demo_config)
    assert pacing.char_seconds > OLD_SECONDS_PER_CHAR
    rc = retime_cast(CAST, pacing)
    roles = [s.role for s in rc.steps]
    assert rc.paced and roles == ["prompt", "type", "type", "enter", "output", "prompt"]
    t = rc.times
    # retime_cast rounds each time to 6 decimals, so a difference of two times is exact to 1e-6.
    assert t[2] - t[1] == pytest.approx(pacing.char_seconds, abs=1e-6)  # one character at typing_cps
    assert t[4] - t[3] == pytest.approx(pacing.pause_after_command_s, abs=1e-6) and pacing.pause_after_command_s > 0
    assert t[5] - t[4] >= pacing.pause_after_output_s > 0


def test_c4_terminal_has_coloured_prompt_cursor_and_highlighted_command(demo_config, style):
    """2.13: realistic terminal window, prompt, visible cursor, current command highlighted."""
    from ddi_ai.video_pipeline.compositor import snapshot_lines
    from ddi_ai.video_pipeline.demo_render import DemoClipOptions, DemoPacing, frame_plan, prepare_clip

    options = DemoClipOptions(pacing=DemoPacing.from_config(demo_config), layout=demo_config.layout,
                              min_font=demo_config.min_font_px, prompt=demo_config.prompt,
                              title="bash — Installing Docker", tool="docker")  # fmt: skip
    clip = prepare_clip(CAST, style, options)
    last = clip.states[-1]
    assert snapshot_lines(last.snap)[0] == f"{demo_config.prompt}ls"
    assert last.highlight is not None
    plan = frame_plan(clip.states, clip.layout, start_frame=0, frames=60, freeze_frames=60)
    assert {key.cursor_on for key, _ in plan} == {True, False}  # block cursor shown and blinking
    assert clip.render(plan[0][0]).size == (1920, 1080)


def test_c4_zoom_keeps_text_at_the_configured_minimum_font(demo_config, style):
    """2.15: zoom / re-wrap keeps on-screen text at least ``min_font_px`` at 1080p."""
    from ddi_ai.video_pipeline.demo_render import demo_layout

    for content_cols in (20, 100, 240):
        layout = demo_layout(style, cols=240, content_cols=content_cols, min_font=demo_config.min_font_px,
                             mode=demo_config.layout)  # fmt: skip
        assert layout.font_size >= demo_config.min_font_px


def test_c4_tool_icon_has_a_recorded_source_and_licence(tmp_path):
    """2.16: a recognisable tool gets an icon whose source and licence are recorded."""
    from ddi_ai.video_pipeline.icons import detect_tool, tool_icon

    tool = detect_tool(["docker run hello-world"])
    assert tool == "docker"
    icon = tool_icon(tool, 64, fill="#1d3557", text_color="#ffffff", icons_dir=tmp_path)
    assert icon is not None and icon.source.strip() and icon.licence.strip()
