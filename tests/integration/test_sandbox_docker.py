"""Real-Docker tests for the sandbox manager (tasks 16.1, 16.2).

Skipped when the ``docker`` package is missing or no Docker Engine answers
(start Docker Desktop first). The first run pulls ``python:3.12-slim``.

The Docker-in-Docker test starts a PRIVILEGED container, so it also needs
``LUIM_TEST_DIND=1`` (the deprecated ``DDI_TEST_DIND=1`` still works).

    pytest tests/integration/test_sandbox_docker.py -m integration -v
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

from ddi_ai.config.env_names import read
from ddi_ai.config.schema import SandboxSection
from ddi_ai.sandbox.models import SandboxSpec, SandboxTask
from ddi_ai.sandbox.starter import load_reference_solution, load_starter_files, load_validator

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def docker_client():
    docker = pytest.importorskip("docker")
    try:
        client = docker.from_env(timeout=180)
        client.ping()
    except Exception as exc:  # DockerException, connection refused, ...
        pytest.skip(f"Docker Engine not reachable ({type(exc).__name__})")
    yield client
    client.close()


@pytest.fixture
def backend(docker_client):
    from ddi_ai.sandbox.backend import DockerBackend

    return DockerBackend(docker_client)


def env_spec(env: str, image: str, **extra) -> SandboxSpec:
    validator = load_validator(env)
    return SandboxSpec(
        lesson_id="s01e01",
        title=f"{env} integration",
        environment=env,
        image=image,
        starter_files=load_starter_files(env),
        tasks=[SandboxTask(id="t1", title="T", instruction="I", validator_id=validator.id)],
        validators=[validator],
        reference_solution=load_reference_solution(env),
        resources={"cpus": 0.5, "memory_mb": 256, "disk_mb": 64, "pids_limit": 128},
        ttl_minutes=10,
        **extra,
    )


def solve(manager, handle):
    run = manager.exec(handle, ["/bin/sh", "-c", handle.spec.reference_solution], timeout=120)
    assert run.exit_code == 0, run.stderr


def test_python_sandbox_limits_files_validation_and_teardown(backend, docker_client):
    from ddi_ai.sandbox.manager import SandboxManager

    manager = SandboxManager(backend, SandboxSection(ttl_seconds=600, max_concurrent=4))
    handle = manager.create_sandbox(env_spec("python", "python:3.12-slim"))
    try:
        attrs = docker_client.containers.get(handle.container_id).attrs
        host = attrs["HostConfig"]
        assert attrs["State"]["Running"]
        assert host["NanoCpus"] == 500_000_000 and host["Memory"] == 256 * 1024 * 1024
        assert host["PidsLimit"] == 128 and host["ReadonlyRootfs"] is True and host["Privileged"] is False
        assert host["CapDrop"] == ["ALL"] and "no-new-privileges:true" in host["SecurityOpt"]
        assert attrs["Config"]["User"] == "1000:1000"
        assert not any("docker.sock" in (m.get("Source") or "") for m in attrs["Mounts"])
        assert docker_client.networks.get(handle.network_name).attrs["Internal"] is True

        # Starter files are inside the container and owned by the sandbox user.
        run = manager.exec(handle, "stat -c '%u %n' word_count.py && id -u", timeout=10)
        assert run.exit_code == 0 and "1000 word_count.py" in run.stdout and run.stdout.split()[-1] == "1000"
        # Read-only root filesystem, writable workspace, no outbound network.
        assert manager.exec(handle, "touch /etc/x", timeout=10).exit_code != 0
        assert manager.exec(handle, "touch /workspace/x", timeout=10).exit_code == 0
        net = manager.exec(handle, "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 80), 3)\"", timeout=10)
        assert net.exit_code != 0
        # Learners cannot edit validators.
        assert manager.exec(handle, "touch /opt/ddi/x", timeout=10).exit_code != 0
        # exec timeout.
        assert manager.exec(handle, "sleep 30", timeout=2).timed_out

        before = manager.validate_completion(handle)
        assert not before.passed and before.error is None and before.checks
        solve(manager, handle)
        after = manager.validate_completion(handle)
        assert after.passed, after
    finally:
        manager.teardown_sandbox(handle)
    assert not docker_client.containers.list(all=True, filters={"label": f"ddi.sandbox.id={handle.sandbox_id}"})
    assert not docker_client.volumes.list(filters={"label": f"ddi.sandbox.id={handle.sandbox_id}"})
    assert not docker_client.networks.list(filters={"label": f"ddi.sandbox.id={handle.sandbox_id}"})


@pytest.mark.parametrize(("env", "image"), [("linux-shell", "alpine:3.20"), ("git", "alpine/git:2.45.2")])
def test_reference_solutions_pass_their_validators(backend, env, image):
    from ddi_ai.sandbox.manager import SandboxManager

    manager = SandboxManager(backend, SandboxSection(ttl_seconds=600, max_concurrent=4))
    handle = manager.create_sandbox(env_spec(env, image))
    try:
        assert not manager.validate_completion(handle).passed
        solve(manager, handle)
        assert manager.validate_completion(handle).passed
    finally:
        manager.teardown_sandbox(handle)


def test_reaper_removes_expired_sandbox(backend, docker_client):
    from ddi_ai.sandbox.manager import SandboxManager

    past = datetime.now(UTC) - timedelta(hours=2)
    manager = SandboxManager(backend, SandboxSection(ttl_seconds=600, max_concurrent=4), clock=lambda: past)
    handle = manager.create_sandbox(env_spec("linux-shell", "alpine:3.20"))
    removed = manager.cleanup_expired(now=datetime.now(UTC))
    assert handle.sandbox_id in removed
    assert not docker_client.containers.list(all=True, filters={"label": f"ddi.sandbox.id={handle.sandbox_id}"})


@pytest.mark.skipif(read(os.environ, "TEST_DIND") != "1", reason="privileged dind test: set LUIM_TEST_DIND=1")
def test_docker_lesson_pushes_to_local_registry(backend):
    from ddi_ai.sandbox.manager import SandboxManager

    manager = SandboxManager(backend, SandboxSection(ttl_seconds=600, max_concurrent=4, allow_dind=True))
    spec = env_spec("docker", "docker:27-cli", requires_dind=True, registry=True)
    spec = spec.model_copy(update={"resources": spec.resources.model_copy(update={"memory_mb": 1024, "disk_mb": 256})})
    handle = manager.create_sandbox(spec)
    try:
        # dockerd needs a few seconds to come up.
        ready = manager.exec(handle, "for i in $(seq 30); do docker info >/dev/null 2>&1 && exit 0; sleep 1; done; exit 1", timeout=40)
        assert ready.exit_code == 0, ready.stderr
        # The learner shares the daemon's netns: daemon on localhost, `docker` alias and registry still resolve.
        assert manager.exec(handle, "echo $DOCKER_HOST", timeout=10).stdout.strip() == "tcp://localhost:2375"
        assert manager.exec(handle, "echo $PATH", timeout=10).stdout.startswith("/workspace/.local/bin:")
        alias = manager.exec(handle, "docker -H tcp://docker:2375 version --format '{{.Server.Version}}'", timeout=20)
        assert alias.exit_code == 0, alias.stderr
        registry = manager.exec(handle, "wget -qO- http://registry:5000/v2/", timeout=20)
        assert registry.exit_code == 0, registry.stderr
        solve(manager, handle)
        assert manager.validate_completion(handle).passed
    finally:
        manager.teardown_sandbox(handle)
