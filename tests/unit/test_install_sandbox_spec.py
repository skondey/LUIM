"""Install sandbox spec, allow-list config and the ``demo_missing`` EDL marker (bugfix C6, task 3.3).

Offline: pure functions, fixture script from ``tests/fixtures/author_voice_fix``.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ddi_ai.agents.sandbox_builder import INSTALL_BASE_IMAGE, install_sandbox_spec, uses_install_sandbox
from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.agents.video_producer import build_edl
from ddi_ai.config.schema import SandboxSection
from ddi_ai.models.course import DemoPlan
from ddi_ai.visuals.demo_share import demo_presence_gate
from tests.unit.author_fix_helpers import fixture_json, install_lesson

INSTALL_DEMO = {
    "kind": "screen_capture",
    "rationale": "",
    "steps": ["install Docker Desktop on Windows", "install Docker Engine on Ubuntu", "verify from the command line"],
    "requires_sandbox_execution": True,
    "sandbox_kind": "install",
}
ALLOW = ["download.docker.com"]


def test_empty_allowlist_blocks_an_install_lesson_with_a_named_reason():
    lesson = install_lesson(demo=INSTALL_DEMO)
    assert uses_install_sandbox(lesson)

    spec = install_sandbox_spec(lesson, fixture_json("docker_s01e03.script.json"), SandboxSection())

    assert spec.status == "blocked" and "install_egress_allowlist is empty" in (spec.blocked_reason or "")
    assert spec.base_image == INSTALL_BASE_IMAGE == "ubuntu:24.04" and spec.tool_preinstalled is False
    assert spec.not_recorded == ["install Docker Desktop on Windows"]
    assert spec.setup_steps == ["install Docker Engine on Ubuntu", "verify from the command line"]
    assert spec.verification_commands == ["docker --version", "docker info"]
    assert spec.sources[0]["url"] == "https://docs.docker.com/engine/install/"


def test_allowlist_needs_network_and_an_install_runner():
    lesson = install_lesson(demo=INSTALL_DEMO)
    off = install_sandbox_spec(lesson, None, SandboxSection(install_egress_allowlist=ALLOW))
    assert off.status == "blocked" and "network_enabled is false" in (off.blocked_reason or "")
    on = install_sandbox_spec(lesson, None, SandboxSection(install_egress_allowlist=ALLOW, network_enabled=True))
    assert on.status == "blocked" and "cannot run an install sandbox" in (on.blocked_reason or "")
    assert on.egress_allowlist == ALLOW


@pytest.mark.parametrize("host", ["https://download.docker.com", "*.docker.com", "download.docker.com/linux", ""])
def test_allowlist_takes_host_names_only(host):
    with pytest.raises(ValidationError):
        SandboxSection(install_egress_allowlist=[host])


def test_sandbox_kind_is_left_out_of_dumps_while_unset():
    assert "sandbox_kind" not in DemoPlan().model_dump()
    assert DemoPlan.model_validate(INSTALL_DEMO).model_dump()["sandbox_kind"] == "install"


def test_unrecorded_screen_capture_in_a_hands_on_lesson_is_demo_missing():
    data = fixture_json("docker_s01e03.script.json")
    data["sections"][2]["shot"] = "screen_capture"
    edl = build_edl(LessonScriptDocument.model_validate(data), fps=30)

    entry = edl.entries[2]
    assert entry.render == "slide" and entry.fallback_kind == "demo_missing"
    assert "not recorded" in entry.heading
    result = demo_presence_gate(edl, None, install_lesson())
    assert result is not None and result.passed is False and "shot_03" in result.reason
