"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.19, 3.20).

The install sandbox the C6 fix adds must not loosen the existing sandbox defaults, and the
demo-heavy policy must resolve as before.

Observed on the unfixed code (read, not run):

* ``SandboxSection`` (``ddi_ai/config/schema.py``) and ``config/base.yaml``: ``network_enabled``,
  ``allow_dind`` and ``dind_dedicated_host`` default to false; limits 1 CPU, 2048 MB memory,
  4096 MB disk, 256 PIDs, 3600 s TTL; every limit must be > 0 (``cpu_limit`` <= 64).
* ``AppConfig.strict_problems`` (the prod start check) names ``sandbox.allow_dind`` iff
  ``allow_dind`` is true and ``dind_dedicated_host`` is false.
* ``SandboxManager`` (``ddi_ai/sandbox/manager.py``): ``check_policy`` refuses egress unless
  ``network_enabled`` and Docker-in-Docker unless ``allow_dind``; the learner container is
  never privileged, drops every capability, sets ``no-new-privileges``, has resources
  clamped to the config and an internal network unless egress was allowed. Only the dind
  sidecar is privileged.
* ``validate_demo_settings`` / ``resolve_demo_emphasis`` (``ddi_ai/visuals/demo_share.py``)
  with the configured ``video`` section: ``demo_heavy`` (or none) -> ``video.demo_ratio_target``,
  ``balanced`` -> 0.35, ``off`` -> 0, a number in [0, 0.95] -> itself; out-of-range
  ``video.demo_ratio_target`` is refused when the config is built.

Offline: the in-memory container backend of ``tests/unit/test_sandbox_manager.py``; no Docker.
"""

from __future__ import annotations

import functools
from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import SandboxSection, VideoSection
from ddi_ai.sandbox.manager import LABEL_ROLE, SandboxManager, SandboxPolicyError
from ddi_ai.visuals.demo_share import BALANCED_DEMO_RATIO, validate_demo_settings
from tests.unit.test_sandbox_manager import T0, Clock, FakeBackend, template_spec

DIND_PROBLEM = "sandbox.allow_dind"


# ------------------------------------------------------------------ 3.19 defaults


def test_sandbox_defaults_are_closed():
    """**Validates: Requirements 3.19**: egress and Docker-in-Docker off unless configured."""
    for section in (SandboxSection(), load_config("test", env={}).sandbox):
        assert section.network_enabled is False
        assert section.allow_dind is False
        assert section.dind_dedicated_host is False
    base = SandboxSection()
    assert (base.cpu_limit, base.memory_mb, base.disk_mb, base.pids_limit, base.ttl_seconds) == (
        1.0, 2048, 4096, 256, 3600,
    )  # fmt: skip


@pytest.mark.parametrize(
    "field, value",
    [("cpu_limit", 0), ("cpu_limit", 65), ("memory_mb", 0), ("disk_mb", -1), ("ttl_seconds", 0),
     ("pids_limit", 0), ("max_concurrent", 0)],
)  # fmt: skip
def test_sandbox_limits_must_be_positive(field, value):
    """**Validates: Requirements 3.19**: a limit can be tightened, never switched off."""
    with pytest.raises(ValidationError):
        SandboxSection(**{field: value})


@functools.cache
def strict_problems(allow_dind: bool, dedicated: bool) -> tuple[str, ...]:
    config = load_config("test", env={}, overrides={"sandbox": {"allow_dind": allow_dind,
                                                                "dind_dedicated_host": dedicated}})  # fmt: skip
    return tuple(config.strict_problems())


@pytest.mark.parametrize("allow_dind", [False, True])
@pytest.mark.parametrize("dedicated", [False, True])
def test_prod_strict_check_refuses_dind_off_a_dedicated_host(allow_dind, dedicated):
    """**Validates: Requirements 3.19**: the prod start check refuses dind unless the host is dedicated."""
    named = any(DIND_PROBLEM in p for p in strict_problems(allow_dind, dedicated))
    assert named == (allow_dind and not dedicated)


# ------------------------------------------------------------------ 3.19 policy and learner container

limits = st.fixed_dictionaries({
    "cpu_limit": st.sampled_from([0.25, 0.5, 1.0, 2.0, 4.0]),
    "memory_mb": st.integers(min_value=64, max_value=8192),
    "disk_mb": st.integers(min_value=16, max_value=8192),
    "pids_limit": st.integers(min_value=16, max_value=4096),
    "ttl_seconds": st.integers(min_value=60, max_value=7200),
    "network_enabled": st.booleans(),
    "allow_dind": st.booleans(),
})  # fmt: skip


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cfg=limits, env=st.sampled_from(["python", "linux-shell", "docker"]), egress=st.booleans())
def test_sandbox_policy_and_learner_container_security(cfg, env, egress):
    """**Validates: Requirements 3.19** (Property 2)."""
    section = SandboxSection(max_concurrent=5, **cfg)
    backend = FakeBackend()
    manager = SandboxManager(backend, section, clock=Clock(), sleep=lambda _s: None)
    spec = template_spec(env, allow_egress=egress)

    refused = (egress and not section.network_enabled) or (spec.requires_dind and not section.allow_dind)
    if refused:
        with pytest.raises(SandboxPolicyError):
            manager.create_sandbox(spec)
        assert backend.containers == {}
        return

    handle = manager.create_sandbox(spec)
    learner = backend.learner()
    assert learner.privileged is False
    assert tuple(learner.cap_drop) == ("ALL",) and tuple(learner.cap_add) == ()
    assert "no-new-privileges:true" in learner.security_opt
    assert learner.cpus == min(spec.resources.cpus, section.cpu_limit)
    assert learner.memory_mb == min(spec.resources.memory_mb, section.memory_mb)
    assert learner.pids_limit == min(spec.resources.pids_limit, section.pids_limit)
    assert handle.expires_at - T0 <= timedelta(seconds=section.ttl_seconds)
    assert backend.networks[handle.network_name]["internal"] is (not egress)
    ws = backend.volumes[f"ddi-sbx-{handle.sandbox_id}-ws"]["driver_opts"]
    assert f"size={min(spec.resources.disk_mb, section.disk_mb)}m" in ws["o"]
    # Only the Docker-in-Docker daemon sidecar may be privileged, never a learner shell.
    for container in backend.containers.values():
        config = container["config"]
        if config.privileged:
            assert config.labels.get(LABEL_ROLE) == "dind" and section.allow_dind


# ------------------------------------------------------------------ 3.20 demo emphasis


@settings(max_examples=60, deadline=None)
@given(
    target=st.floats(min_value=0.0, max_value=0.95, allow_nan=False),
    emphasis=st.one_of(
        st.sampled_from([None, "demo_heavy", "balanced", "off", " Balanced ", "OFF"]),
        st.floats(min_value=0.0, max_value=0.95, allow_nan=False),
    ),
)
def test_demo_emphasis_resolves_against_the_configured_target(target, emphasis):
    """**Validates: Requirements 3.20** (Property 2)."""
    video = VideoSection(demo_ratio_target=target)
    resolved = validate_demo_settings(emphasis, video)
    name = emphasis.strip().lower() if isinstance(emphasis, str) else emphasis
    if name in (None, "demo_heavy"):
        assert resolved == target
    elif name == "balanced":
        assert resolved == BALANCED_DEMO_RATIO == 0.35
    elif name == "off":
        assert resolved == 0.0
    else:
        assert resolved == float(emphasis)


@pytest.mark.parametrize("target", [-0.01, 0.96, 1.0])
def test_out_of_range_demo_ratio_target_is_refused(target):
    """**Validates: Requirements 3.20**: ``video.demo_ratio_target`` stays within 0..0.95."""
    with pytest.raises(ValidationError):
        VideoSection(demo_ratio_target=target)


def test_configured_demo_ratio_target_default():
    """**Validates: Requirements 3.20**: demo_heavy is the configured 0.7 target."""
    assert validate_demo_settings(None, load_config("test", env={}).video) == 0.7
