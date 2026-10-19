"""Unit tests for the sandbox manager (tasks 16.1, 16.2; Req 4.3, 16). Fake container backend, no Docker."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from ddi_ai.config.schema import SandboxSection
from ddi_ai.sandbox.backend import (
    ContainerBackend,
    ContainerConfig,
    ContainerInfo,
    ResourceInfo,
    SandboxBackendError,
    VolumeMount,
)
from ddi_ai.sandbox.manager import (
    DOCKER_HOST_ENV,
    LABEL_EXPIRES,
    LABEL_ROLE,
    SandboxCapacityError,
    SandboxError,
    SandboxManager,
    SandboxPolicyError,
)
from ddi_ai.sandbox.models import (
    DIND_IMAGE,
    REGISTRY_IMAGE,
    ExecResult,
    SandboxSpec,
    SandboxTask,
)
from ddi_ai.sandbox.starter import load_reference_solution, load_starter_files, load_validator

T0 = datetime(2025, 1, 15, 10, 0, tzinfo=UTC)
PASS_JSON = '{"passed":true,"checks":[{"name":"file_exists","passed":true,"message":"ok"}]}'
FAIL_JSON = '{"passed":false,"checks":[{"name":"file_exists","passed":false,"message":"missing"}]}'


# ------------------------------------------------------------------ fakes


class FakeBackend:
    """In-memory ContainerBackend that records every call."""

    def __init__(self) -> None:
        self.pulled: list[str] = []
        self.networks: dict[str, dict] = {}
        self.volumes: dict[str, dict] = {}
        self.containers: dict[str, dict] = {}
        self.archives: list[tuple[str, str, bytes]] = []
        self.execs: list[dict] = []
        self.exec_reply: Callable[[Sequence[str]], ExecResult] = lambda cmd: ExecResult(PASS_JSON, "", 0, 0.1)
        self.fail_run_for: str | None = None  # container name suffix that fails to start
        self.fail_archive = False
        self._n = 0

    def ping(self) -> bool:
        return True

    def ensure_image(self, image: str) -> None:
        self.pulled.append(image)

    def create_network(self, name: str, *, internal: bool, labels: Mapping[str, str]) -> str:
        self.networks[name] = {"internal": internal, "labels": dict(labels)}
        return f"net-{name}"

    def remove_network(self, name: str) -> bool:
        return self.networks.pop(name, None) is not None

    def create_volume(self, name: str, *, labels: Mapping[str, str], driver_opts: Mapping[str, str] | None = None) -> str:
        self.volumes[name] = {"labels": dict(labels), "driver_opts": dict(driver_opts or {})}
        return name

    def remove_volume(self, name: str) -> bool:
        return self.volumes.pop(name, None) is not None

    def run_container(self, config: ContainerConfig) -> str:
        if self.fail_run_for and config.name.endswith(self.fail_run_for):
            raise SandboxBackendError(f"boom starting {config.name}")
        self._n += 1
        cid = f"cid{self._n}"
        self.containers[cid] = {"config": config, "status": "running"}
        return cid

    def stop_container(self, container_id: str, *, timeout: int = 5) -> bool:
        if container_id in self.containers:
            self.containers[container_id]["status"] = "exited"
            return True
        return False

    def remove_container(self, container_id: str) -> bool:
        return self.containers.pop(container_id, None) is not None

    def put_archive(self, container_id: str, path: str, data: bytes) -> None:
        if self.fail_archive:
            raise SandboxBackendError("archive refused")
        self.archives.append((container_id, path, data))

    def exec(self, container_id, command, *, user=None, workdir=None, environment=None, timeout=30) -> ExecResult:
        self.execs.append({"id": container_id, "cmd": list(command), "user": user, "workdir": workdir,
                           "timeout": timeout, "env": dict(environment or {})})
        return self.exec_reply(command)

    @staticmethod
    def _match(have: Mapping[str, str], want: Mapping[str, str]) -> bool:
        return all(have.get(k) == v for k, v in want.items())

    def list_containers(self, labels: Mapping[str, str]) -> list[ContainerInfo]:
        return [
            ContainerInfo(cid, c["config"].name, c["status"], dict(c["config"].labels))
            for cid, c in self.containers.items()
            if self._match(c["config"].labels, labels)
        ]

    def list_networks(self, labels: Mapping[str, str]) -> list[ResourceInfo]:
        return [ResourceInfo(n, d["labels"]) for n, d in self.networks.items() if self._match(d["labels"], labels)]

    def list_volumes(self, labels: Mapping[str, str]) -> list[ResourceInfo]:
        return [ResourceInfo(n, d["labels"]) for n, d in self.volumes.items() if self._match(d["labels"], labels)]

    def learner(self) -> ContainerConfig:
        (c,) = [c["config"] for c in self.containers.values() if c["config"].labels.get(LABEL_ROLE) == "learner"]
        return c

    def role(self, role: str) -> ContainerConfig:
        (c,) = [c["config"] for c in self.containers.values() if c["config"].labels.get(LABEL_ROLE) == role]
        return c


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def template_spec(env: str = "python", **overrides) -> SandboxSpec:
    validator = load_validator(env)
    data = {
        "lesson_id": "s01e02",
        "title": f"{env} practice",
        "environment": env,
        "image": {
            "python": "python:3.12-slim", "docker": "docker:27-cli", "linux-shell": "alpine:3.20",
            "node": "node:22-slim", "git": "alpine/git:2.45.2", "sql": "python:3.12-slim",
            "spreadsheet": "python:3.12-slim", "documents": "python:3.12-slim",
        }[env],
        "starter_files": load_starter_files(env),
        "tasks": [SandboxTask(id="task-1", title="Do it", instruction="Follow README.md", validator_id=validator.id)],
        "validators": [validator],
        "reference_solution": load_reference_solution(env),
        "requires_dind": env == "docker",
        "registry": env == "docker",
    }
    data.update(overrides)
    return SandboxSpec(**data)


def make_manager(backend: FakeBackend | None = None, clock: Clock | None = None, **config) -> SandboxManager:
    settings = {"cpu_limit": 1.0, "memory_mb": 512, "disk_mb": 256, "ttl_seconds": 3600, "max_concurrent": 5}
    settings.update(config)
    return SandboxManager(backend or FakeBackend(), SandboxSection(**settings), clock=clock or Clock())


def tar_members(data: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {m.name: m for m in tar.getmembers()}


# ------------------------------------------------------------- create


def test_fake_backend_satisfies_protocol():
    assert isinstance(FakeBackend(), ContainerBackend)


def test_create_applies_limits_and_security_options():
    backend = FakeBackend()
    manager = make_manager(backend)
    handle = manager.create_sandbox(template_spec(), student_id="student-42")

    c = backend.learner()
    assert c.image == "python:3.12-slim" and backend.pulled == ["python:3.12-slim"]
    assert c.user == "1000:1000"
    assert tuple(c.cap_drop) == ("ALL",) and tuple(c.cap_add) == ()
    assert "no-new-privileges:true" in c.security_opt
    assert c.read_only is True and c.privileged is False and c.init is True
    assert (c.cpus, c.memory_mb, c.pids_limit) == (1.0, 512, 256)  # memory clamped from 1024 to config
    assert c.tmpfs == {"/tmp": "rw,nosuid,nodev,size=64m"}
    assert {m.target for m in c.mounts} == {"/workspace", "/opt/ddi"}
    assert all(m.source.startswith(f"ddi-sbx-{handle.sandbox_id}") for m in c.mounts)
    assert not any("docker.sock" in m.source for m in c.mounts)
    assert c.environment["HOME"] == "/workspace" and "DOCKER_HOST" not in c.environment

    # Isolated per-sandbox network without egress.
    assert c.network == handle.network_name and backend.networks[handle.network_name]["internal"] is True
    # Labels and TTL (default 60 min); the main process exits by itself after the TTL.
    assert c.labels["ddi.sandbox"] == "1" and c.labels["ddi.sandbox.id"] == handle.sandbox_id
    assert c.labels["ddi.student"] != "student-42"  # hashed, never the raw id
    assert int(c.labels[LABEL_EXPIRES]) == int((T0 + timedelta(minutes=60)).timestamp())
    assert handle.expires_at == T0 + timedelta(minutes=60)
    assert "sleep 3600" in " ".join(c.command)

    # Disk limit: tmpfs-backed workspace volume, owned by the sandbox user.
    ws = backend.volumes[f"ddi-sbx-{handle.sandbox_id}-ws"]["driver_opts"]
    assert ws["type"] == "tmpfs" and "size=256m" in ws["o"] and "uid=1000" in ws["o"]
    assert "uid=0" in backend.volumes[f"ddi-sbx-{handle.sandbox_id}-tools"]["driver_opts"]["o"]


def test_starter_files_are_copied_as_in_memory_tar():
    backend = FakeBackend()
    handle = make_manager(backend).create_sandbox(template_spec("linux-shell"))
    ((cid, path, data),) = backend.archives
    assert (cid, path) == (handle.container_id, "/workspace")
    members = tar_members(data)
    assert {"README.md", "logs", "logs/app.log"} <= set(members)
    log = members["logs/app.log"]
    assert (log.uid, log.gid, log.mode) == (1000, 1000, 0o644)
    assert members["logs"].isdir()


def test_ttl_is_clamped_to_config():
    backend = FakeBackend()
    handle = make_manager(backend, ttl_seconds=300).create_sandbox(template_spec(ttl_minutes=60))
    assert handle.expires_at == T0 + timedelta(seconds=300)
    assert "sleep 300" in " ".join(backend.learner().command)


def test_egress_is_opt_in_and_needs_config():
    with pytest.raises(SandboxPolicyError, match="network_enabled"):
        make_manager().create_sandbox(template_spec(allow_egress=True))
    backend = FakeBackend()
    handle = make_manager(backend, network_enabled=True).create_sandbox(template_spec(allow_egress=True))
    assert backend.networks[handle.network_name]["internal"] is False


def test_capacity_limit():
    backend = FakeBackend()
    manager = make_manager(backend, max_concurrent=1)
    manager.create_sandbox(template_spec())
    with pytest.raises(SandboxCapacityError):
        manager.create_sandbox(template_spec())


def test_failed_start_rolls_back_everything():
    backend = FakeBackend()
    backend.fail_archive = True  # learner started, copying starter files fails
    with pytest.raises(SandboxBackendError):
        make_manager(backend).create_sandbox(template_spec())
    assert backend.containers == {} and backend.volumes == {} and backend.networks == {}


def test_refuses_host_and_docker_socket_mounts():
    bad = ContainerConfig(
        name="x", image="alpine:3.20", network="n", labels={},
        mounts=(VolumeMount("/var/run/docker.sock", "/var/run/docker.sock"),),
    )
    with pytest.raises(SandboxPolicyError):
        SandboxManager._check_mounts(bad)
    host = ContainerConfig(name="x", image="alpine:3.20", network="n", labels={}, mounts=(VolumeMount("C:/Users", "/host"),))
    with pytest.raises(SandboxPolicyError):
        SandboxManager._check_mounts(host)


# --------------------------------------------------- docker lessons


def test_dind_refused_unless_allowed():
    backend = FakeBackend()
    with pytest.raises(SandboxPolicyError, match="allow_dind"):
        make_manager(backend).create_sandbox(template_spec("docker"))
    assert backend.pulled == [] and backend.containers == {} and backend.networks == {}


def test_registry_and_dind_sidecars_are_wired_on_the_sandbox_network():
    backend = FakeBackend()
    handle = make_manager(backend, allow_dind=True).create_sandbox(template_spec("docker"))

    assert set(backend.pulled) == {"docker:27-cli", REGISTRY_IMAGE, DIND_IMAGE}
    assert set(handle.sidecars) == {"registry", "dind"}
    registry, dind, learner = backend.role("registry"), backend.role("dind"), backend.learner()
    assert {registry.network, dind.network, learner.network} == {handle.network_name}
    assert backend.networks[handle.network_name]["internal"] is True  # no route to the real Docker Hub

    assert registry.image == REGISTRY_IMAGE and tuple(registry.network_aliases) == ("registry",)
    assert registry.privileged is False and tuple(registry.cap_drop) == ("ALL",) and registry.read_only
    assert "/var/lib/registry" in registry.tmpfs

    assert dind.image == DIND_IMAGE and dind.privileged is True  # the documented security tradeoff
    assert tuple(dind.network_aliases) == ("docker",)
    assert "--insecure-registry=registry:5000" in dind.command
    assert dind.environment["DOCKER_TLS_CERTDIR"] == ""

    assert learner.privileged is False and learner.user == "1000:1000"
    assert learner.environment["DOCKER_HOST"] == DOCKER_HOST_ENV == "tcp://localhost:2375"
    assert learner.environment["DDI_REGISTRY"] == "registry:5000"
    assert f"ddi-sbx-{handle.sandbox_id}-dind" in handle.volumes


def test_dind_learner_shares_the_daemon_network_namespace():
    backend = FakeBackend()
    handle = make_manager(backend, allow_dind=True).create_sandbox(template_spec("docker"))
    learner = backend.learner()
    # Published ports of inner containers are on the learner's localhost.
    assert learner.network_mode == f"container:{handle.sidecars['dind']}"
    assert learner.hostname is None and tuple(learner.network_aliases) == ()
    # Still unprivileged and locked down.
    assert learner.privileged is False and tuple(learner.cap_drop) == ("ALL",) and tuple(learner.cap_add) == ()
    assert "no-new-privileges:true" in learner.security_opt and learner.read_only is True
    # The sidecars stay on the sandbox network (registry alias resolvable from the shared netns).
    assert backend.role("dind").network_mode is None and backend.role("registry").network_mode is None
    # The readiness probe uses the learner's DOCKER_HOST.
    probe = next(e for e in backend.execs if e["cmd"][:2] == ["docker", "version"])
    assert probe["id"] == handle.container_id and probe["env"]["DOCKER_HOST"] == "tcp://localhost:2375"


def test_non_dind_learner_keeps_its_own_network():
    backend = FakeBackend()
    handle = make_manager(backend).create_sandbox(template_spec())
    learner = backend.learner()
    assert learner.network_mode is None and learner.hostname == "sandbox"
    assert learner.network == handle.network_name


class _FakeDockerClient:
    """Just enough of docker.DockerClient for DockerBackend.run_container."""

    def __init__(self) -> None:
        self.run_kwargs: dict = {}
        client = self

        class _Containers:
            def run(self, **kwargs):
                client.run_kwargs = kwargs
                return type("C", (), {"id": "abc"})()

        class _Api:
            def create_endpoint_config(self, aliases):
                return {"Aliases": aliases}

        self.containers, self.api = _Containers(), _Api()


def test_docker_backend_network_mode_excludes_network_aliases_and_hostname():
    pytest.importorskip("docker")
    from ddi_ai.sandbox.backend import DockerBackend

    client = _FakeDockerClient()
    backend = DockerBackend(client)
    shared = ContainerConfig(name="l", image="docker:27-cli", network="net", labels={}, hostname="sandbox",
                             network_aliases=("x",), network_mode="container:dind1")
    assert backend.run_container(shared) == "abc"
    kw = client.run_kwargs
    assert kw["network_mode"] == "container:dind1"
    assert "network" not in kw and "hostname" not in kw and "networking_config" not in kw

    backend.run_container(ContainerConfig(name="d", image=DIND_IMAGE, network="net", labels={}, network_aliases=("docker",)))
    kw = client.run_kwargs
    assert kw["network"] == "net" and "network_mode" not in kw and "net" in kw["networking_config"]


@pytest.mark.parametrize("env", ["python", "docker"])
def test_learner_path_starts_with_workspace_local_bin(env):
    backend = FakeBackend()
    make_manager(backend, allow_dind=True).create_sandbox(template_spec(env))
    path = backend.learner().environment["PATH"].split(":")
    assert path[0] == "/workspace/.local/bin" and "/usr/local/bin" in path and "/bin" in path


def _dind_manager(backend: FakeBackend, sleeps: list[float], **config) -> SandboxManager:
    manager = make_manager(backend, allow_dind=True, **config)
    manager.sleep = sleeps.append  # no real waiting
    return manager


def test_dind_waits_until_inner_daemon_answers():
    backend, sleeps = FakeBackend(), []
    replies = iter([ExecResult("", "Cannot connect to the Docker daemon", 1, 0.1)] * 3)
    backend.exec_reply = lambda cmd: next(replies, ExecResult("27.3.1\n", "", 0, 0.1))
    handle = _dind_manager(backend, sleeps).create_sandbox(template_spec("docker"))

    probes = [e for e in backend.execs if e["cmd"][:2] == ["docker", "version"]]
    assert len(probes) == 4 and all(p["id"] == handle.container_id for p in probes)
    assert sleeps == [0.5, 0.5, 0.5]
    assert len(backend.containers) == 3  # learner + dind + registry still running


def test_dind_not_ready_times_out_and_tears_down():
    backend, sleeps = FakeBackend(), []
    backend.exec_reply = lambda cmd: ExecResult("", "Cannot connect to the Docker daemon", 1, 0.1)
    manager = _dind_manager(backend, sleeps, dind_ready_timeout_seconds=2)
    with pytest.raises(SandboxError, match=r"did not become ready within 2s"):
        manager.create_sandbox(template_spec("docker"))
    assert len(backend.execs) == 4 and len(sleeps) == 3
    assert backend.containers == {} and backend.volumes == {} and backend.networks == {}


# ------------------------------------------------------------- exec


def test_exec_wraps_timeout_and_runs_as_sandbox_user():
    backend = FakeBackend()
    manager = make_manager(backend)
    handle = manager.create_sandbox(template_spec())
    backend.exec_reply = lambda cmd: ExecResult("a\n", "", 0, 0.2)
    run = manager.exec(handle, "ls", timeout=5)
    assert run.stdout == "a\n" and run.exit_code == 0 and not run.timed_out
    call = backend.execs[-1]
    assert call["cmd"] == ["timeout", "5", "/bin/sh", "-c", "ls"]
    assert (call["user"], call["workdir"], call["id"]) == ("1000:1000", "/workspace", handle.container_id)

    backend.exec_reply = lambda cmd: ExecResult("", "", 124, 5.0)
    assert manager.exec(handle, ["sleep", "60"], timeout=5).timed_out


# ------------------------------------------------------- validation


def _handle(backend: FakeBackend, env: str = "python"):
    manager = make_manager(backend)
    return manager, manager.create_sandbox(template_spec(env))


def test_validate_completion_pass_copies_root_owned_validator():
    backend = FakeBackend()
    manager, handle = _handle(backend)
    result = manager.validate_completion(handle)
    assert result.passed and result.error is None and [c.name for c in result.checks] == ["file_exists"]

    cid, path, data = backend.archives[-1]
    assert (cid, path) == (handle.container_id, "/opt/ddi")
    member = tar_members(data)["validators/python.sh"]
    assert (member.uid, member.gid, member.mode) == (0, 0, 0o755)
    assert backend.execs[-1]["cmd"][2:] == ["bash", "/opt/ddi/validators/python.sh"]


def test_validate_completion_fail():
    backend = FakeBackend()
    manager, handle = _handle(backend)
    backend.exec_reply = lambda cmd: ExecResult(FAIL_JSON + "\n", "", 1, 0.3)
    result = manager.validate_completion(handle, "python-check")
    assert not result.passed and result.error is None
    assert result.checks[0].message == "missing" and result.exit_code == 1


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        "all good!",
        "checking...\n" + PASS_JSON,  # prose around the JSON
        PASS_JSON + PASS_JSON,  # two objects
        '{"passed":"true","checks":[{"name":"a","passed":true,"message":""}]}',  # string, not bool
        '{"passed":true,"checks":[]}',  # no real-state checks
        '{"passed":true}',
        '{"passed":true,"checks":[{"name":"a","passed":true,"message":"ok"}],"score":1}',  # unknown key
        "[true]",
    ],
)
def test_validate_completion_malformed_output_fails(stdout):
    backend = FakeBackend()
    manager, handle = _handle(backend)
    backend.exec_reply = lambda cmd: ExecResult(stdout, "", 0, 0.1)
    result = manager.validate_completion(handle)
    assert not result.passed and result.error.startswith("malformed validator output")


def test_validate_completion_inconsistent_results_fail():
    backend = FakeBackend()
    manager, handle = _handle(backend)
    mixed = '{"passed":true,"checks":[{"name":"a","passed":true,"message":""},{"name":"b","passed":false,"message":""}]}'
    backend.exec_reply = lambda cmd: ExecResult(mixed, "", 0, 0.1)
    assert not manager.validate_completion(handle).passed
    backend.exec_reply = lambda cmd: ExecResult(PASS_JSON, "", 2, 0.1)
    result = manager.validate_completion(handle)
    assert not result.passed and "exited with 2" in result.error


def test_validate_completion_timeout_fails():
    backend = FakeBackend()
    manager, handle = _handle(backend)
    backend.exec_reply = lambda cmd: ExecResult("", "", 124, 30.0)  # in-container `timeout` fired
    result = manager.validate_completion(handle)
    assert not result.passed and result.timed_out and "timed out" in result.error
    backend.exec_reply = lambda cmd: ExecResult(PASS_JSON, "", 124, 40.0, timed_out=True)  # backstop fired
    assert manager.validate_completion(handle).timed_out


def test_validate_completion_backend_error_fails_closed():
    backend = FakeBackend()
    manager, handle = _handle(backend)
    backend.fail_archive = True
    result = manager.validate_completion(handle)
    assert not result.passed and "could not run validator" in result.error


# ---------------------------------------------------------- teardown


def test_teardown_removes_containers_volumes_and_network():
    backend = FakeBackend()
    manager = make_manager(backend, allow_dind=True)
    handle = manager.create_sandbox(template_spec("docker"))
    assert len(backend.containers) == 3 and len(backend.volumes) == 3
    assert manager.teardown_sandbox(handle) is True
    assert backend.containers == {} and backend.volumes == {} and backend.networks == {}
    assert manager.get(handle.sandbox_id) is None
    assert manager.teardown_sandbox(handle.sandbox_id) is False  # idempotent


def test_reaper_removes_only_expired_sandboxes():
    backend, clock = FakeBackend(), Clock()
    manager = make_manager(backend, clock=clock)
    old = manager.create_sandbox(template_spec(ttl_minutes=10))
    clock.now = T0 + timedelta(minutes=30)
    fresh = manager.create_sandbox(template_spec(ttl_minutes=60))

    assert manager.cleanup_expired(now=T0 + timedelta(minutes=5)) == []
    assert manager.cleanup_expired() == [old.sandbox_id]  # now = T0+30 > T0+10
    remaining = {c["config"].labels["ddi.sandbox.id"] for c in backend.containers.values()}
    assert remaining == {fresh.sandbox_id}
    assert set(backend.networks) == {fresh.network_name}
    assert all(v["labels"]["ddi.sandbox.id"] == fresh.sandbox_id for v in backend.volumes.values())

    assert manager.cleanup_expired(now=T0 + timedelta(hours=2)) == [fresh.sandbox_id]
    assert backend.containers == {} and backend.volumes == {} and backend.networks == {}


def test_reaper_cleans_orphaned_networks_and_volumes():
    backend = FakeBackend()
    labels = {"ddi.sandbox": "1", "ddi.sandbox.id": "dead", LABEL_EXPIRES: str(int(T0.timestamp()))}
    backend.create_network("ddi-sbx-dead", internal=True, labels=labels)
    backend.create_volume("ddi-sbx-dead-ws", labels=labels)
    assert make_manager(backend).cleanup_expired(now=T0 + timedelta(seconds=1)) == ["dead"]
    assert backend.networks == {} and backend.volumes == {}
