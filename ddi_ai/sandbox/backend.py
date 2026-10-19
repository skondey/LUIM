"""Container backends for the sandbox manager (task 16.1).

:class:`ContainerBackend` is the small surface :class:`~ddi_ai.sandbox.manager.SandboxManager`
needs. :class:`DockerBackend` implements it with the official ``docker`` SDK
(``docker==7.1.0``); unit tests use an in-memory fake.

The backend is deliberately dumb: it creates exactly what it is told. All
security decisions (limits, capabilities, networks, mounts) are made by the
manager and passed in a :class:`ContainerConfig`, so they can be asserted in
unit tests without Docker.
"""

from __future__ import annotations

import concurrent.futures
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ddi_ai.sandbox.models import ExecResult

logger = logging.getLogger(__name__)


class SandboxBackendError(RuntimeError):
    """The container runtime failed or is unavailable."""


@dataclass(frozen=True)
class VolumeMount:
    source: str  # named volume (never a host path)
    target: str
    read_only: bool = False


@dataclass(frozen=True)
class ContainerConfig:
    """Everything needed to start one container."""

    name: str
    image: str
    network: str
    labels: Mapping[str, str]
    command: Sequence[str] | None = None
    entrypoint: Sequence[str] | None = None
    user: str | None = None
    working_dir: str | None = None
    environment: Mapping[str, str] = field(default_factory=dict)
    network_aliases: Sequence[str] = ()
    hostname: str | None = None
    # e.g. "container:<id>": share another container's network namespace. When
    # set, `network`, `network_aliases` and `hostname` are not applied (Docker
    # forbids combining them); `network` is then informational only.
    network_mode: str | None = None
    mounts: Sequence[VolumeMount] = ()
    tmpfs: Mapping[str, str] = field(default_factory=dict)  # path -> mount options
    cpus: float = 1.0
    memory_mb: int = 1024
    pids_limit: int = 256
    cap_drop: Sequence[str] = ("ALL",)
    cap_add: Sequence[str] = ()
    security_opt: Sequence[str] = ("no-new-privileges:true",)
    read_only: bool = True
    privileged: bool = False
    init: bool = True


@dataclass(frozen=True)
class ContainerInfo:
    id: str
    name: str
    status: str
    labels: Mapping[str, str]


@dataclass(frozen=True)
class ResourceInfo:
    """A network or volume found by label."""

    name: str
    labels: Mapping[str, str]


@runtime_checkable
class ContainerBackend(Protocol):
    def ping(self) -> bool: ...

    def ensure_image(self, image: str) -> None:
        """Make the image available locally (pull when missing)."""
        ...

    def create_network(self, name: str, *, internal: bool, labels: Mapping[str, str]) -> str: ...

    def remove_network(self, name: str) -> bool: ...

    def create_volume(
        self, name: str, *, labels: Mapping[str, str], driver_opts: Mapping[str, str] | None = None
    ) -> str: ...

    def remove_volume(self, name: str) -> bool: ...

    def run_container(self, config: ContainerConfig) -> str:
        """Create and start a container; return its id."""
        ...

    def stop_container(self, container_id: str, *, timeout: int = 5) -> bool: ...

    def remove_container(self, container_id: str) -> bool: ...

    def put_archive(self, container_id: str, path: str, data: bytes) -> None: ...

    def exec(
        self,
        container_id: str,
        command: Sequence[str],
        *,
        user: str | None = None,
        workdir: str | None = None,
        environment: Mapping[str, str] | None = None,
        timeout: float = 30,
    ) -> ExecResult: ...

    def list_containers(self, labels: Mapping[str, str]) -> list[ContainerInfo]:
        """All containers (running or not) carrying every given label."""
        ...

    def list_networks(self, labels: Mapping[str, str]) -> list[ResourceInfo]: ...

    def list_volumes(self, labels: Mapping[str, str]) -> list[ResourceInfo]: ...


def _label_filters(labels: Mapping[str, str]) -> list[str]:
    return [f"{k}={v}" for k, v in labels.items()]


class DockerBackend:
    """:class:`ContainerBackend` on the Docker Engine API (Docker Desktop on Windows works).

    ``client`` is an injected ``docker.DockerClient``; by default one is built
    with ``docker.from_env()`` (honours ``DOCKER_HOST``). The HTTP timeout must
    exceed the longest exec, so it defaults to 180 s.
    """

    def __init__(self, client: Any | None = None, *, timeout: int = 180) -> None:
        if client is None:
            try:
                import docker  # official SDK, pinned in requirements.txt
            except ImportError as exc:  # pragma: no cover - dependency missing
                raise SandboxBackendError("the 'docker' package is not installed (pip install docker==7.1.0)") from exc
            try:
                client = docker.from_env(timeout=timeout)
            except Exception as exc:  # docker.errors.DockerException
                raise SandboxBackendError(f"cannot connect to Docker: {exc}") from exc
        self.client = client
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="ddi-sbx-exec")

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _errors() -> tuple[type[BaseException], ...]:
        import docker.errors

        return (docker.errors.DockerException,)

    @staticmethod
    def _not_found() -> type[BaseException]:
        import docker.errors

        return docker.errors.NotFound

    # -- ContainerBackend ------------------------------------------------

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except Exception:
            return False

    def ensure_image(self, image: str) -> None:
        try:
            self.client.images.get(image)
            return
        except self._not_found():
            pass
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot inspect image {image}: {exc}") from exc
        logger.info("pulling sandbox image %s", image)
        try:
            self.client.images.pull(image)
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot pull image {image}: {exc}") from exc

    def create_network(self, name: str, *, internal: bool, labels: Mapping[str, str]) -> str:
        try:
            net = self.client.networks.create(
                name,
                driver="bridge",
                internal=internal,
                attachable=False,
                labels=dict(labels),
                # Containers on different sandbox networks cannot talk; inside one,
                # traffic is allowed (learner <-> dind/registry sidecars).
                options={"com.docker.network.bridge.enable_icc": "true"},
            )
            return str(net.id)
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot create network {name}: {exc}") from exc

    def remove_network(self, name: str) -> bool:
        try:
            self.client.networks.get(name).remove()
            return True
        except self._not_found():
            return False
        except self._errors() as exc:
            logger.warning("cannot remove network %s: %s", name, exc)
            return False

    def create_volume(
        self, name: str, *, labels: Mapping[str, str], driver_opts: Mapping[str, str] | None = None
    ) -> str:
        try:
            vol = self.client.volumes.create(
                name=name, driver="local", driver_opts=dict(driver_opts or {}), labels=dict(labels)
            )
            return str(vol.name)
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot create volume {name}: {exc}") from exc

    def remove_volume(self, name: str) -> bool:
        try:
            self.client.volumes.get(name).remove(force=True)
            return True
        except self._not_found():
            return False
        except self._errors() as exc:
            logger.warning("cannot remove volume %s: %s", name, exc)
            return False

    def run_container(self, config: ContainerConfig) -> str:
        from docker.types import Mount

        mounts = [
            Mount(target=m.target, source=m.source, type="volume", read_only=m.read_only) for m in config.mounts
        ]
        memory = f"{config.memory_mb}m"
        kwargs: dict[str, Any] = {
            "image": config.image,
            "name": config.name,
            "command": list(config.command) if config.command is not None else None,
            "user": config.user,
            "working_dir": config.working_dir,
            "environment": dict(config.environment),
            "labels": dict(config.labels),
            "hostname": config.hostname,
            "mounts": mounts,
            "tmpfs": dict(config.tmpfs),
            "nano_cpus": int(config.cpus * 1_000_000_000),
            "mem_limit": memory,
            "memswap_limit": memory,  # no swap on top of the memory limit
            "pids_limit": config.pids_limit,
            "cap_drop": list(config.cap_drop),
            "cap_add": list(config.cap_add),
            "security_opt": list(config.security_opt),
            "read_only": config.read_only,
            "privileged": config.privileged,
            "init": config.init,
            "ipc_mode": "private",
            "detach": True,
            "stdin_open": False,
            "tty": False,
        }
        if config.entrypoint is not None:
            kwargs["entrypoint"] = list(config.entrypoint)
        if config.network_mode:
            # Shared namespace: Docker rejects network / aliases / hostname alongside it.
            kwargs["network_mode"] = config.network_mode
            kwargs.pop("hostname", None)
        else:
            kwargs["network"] = config.network
        if config.network_aliases and not config.network_mode:
            kwargs["networking_config"] = {
                config.network: self.client.api.create_endpoint_config(aliases=list(config.network_aliases))
            }
        kwargs = {k: v for k, v in kwargs.items() if v is not None}
        try:
            container = self.client.containers.run(**kwargs)
            return str(container.id)
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot start container {config.name}: {exc}") from exc

    def stop_container(self, container_id: str, *, timeout: int = 5) -> bool:
        try:
            self.client.containers.get(container_id).stop(timeout=timeout)
            return True
        except self._not_found():
            return False
        except self._errors() as exc:
            logger.warning("cannot stop container %s: %s", container_id, exc)
            return False

    def remove_container(self, container_id: str) -> bool:
        try:
            self.client.containers.get(container_id).remove(force=True, v=True)
            return True
        except self._not_found():
            return False
        except self._errors() as exc:
            logger.warning("cannot remove container %s: %s", container_id, exc)
            return False

    def put_archive(self, container_id: str, path: str, data: bytes) -> None:
        try:
            ok = self.client.containers.get(container_id).put_archive(path, data)
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot copy files into {container_id}:{path}: {exc}") from exc
        if not ok:
            raise SandboxBackendError(f"docker refused the archive for {container_id}:{path}")

    def exec(
        self,
        container_id: str,
        command: Sequence[str],
        *,
        user: str | None = None,
        workdir: str | None = None,
        environment: Mapping[str, str] | None = None,
        timeout: float = 30,
    ) -> ExecResult:
        api = self.client.api
        start = time.monotonic()
        try:
            exec_id = api.exec_create(
                container_id,
                list(command),
                user=user or "",
                workdir=workdir,
                environment=dict(environment or {}),
                stdout=True,
                stderr=True,
            )["Id"]
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot exec in {container_id}: {exc}") from exc
        # The command is already wrapped in `timeout` by the manager; this is the backstop.
        future = self._pool.submit(api.exec_start, exec_id, demux=True)
        try:
            out, err = future.result(timeout=timeout + 10)
        except concurrent.futures.TimeoutError:
            return ExecResult("", "exec did not return in time", 124, time.monotonic() - start, timed_out=True)
        except self._errors() as exc:
            raise SandboxBackendError(f"exec failed in {container_id}: {exc}") from exc
        duration = time.monotonic() - start
        code = api.exec_inspect(exec_id).get("ExitCode")
        return ExecResult(
            stdout=(out or b"").decode("utf-8", errors="replace"),
            stderr=(err or b"").decode("utf-8", errors="replace"),
            exit_code=int(code) if code is not None else -1,
            duration_seconds=duration,
        )

    def list_containers(self, labels: Mapping[str, str]) -> list[ContainerInfo]:
        try:
            found = self.client.containers.list(all=True, filters={"label": _label_filters(labels)})
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot list containers: {exc}") from exc
        return [ContainerInfo(str(c.id), str(c.name), str(c.status), dict(c.labels or {})) for c in found]

    def list_networks(self, labels: Mapping[str, str]) -> list[ResourceInfo]:
        try:
            found = self.client.networks.list(filters={"label": _label_filters(labels)})
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot list networks: {exc}") from exc
        return [ResourceInfo(str(n.name), dict((n.attrs or {}).get("Labels") or {})) for n in found]

    def list_volumes(self, labels: Mapping[str, str]) -> list[ResourceInfo]:
        try:
            found = self.client.volumes.list(filters={"label": _label_filters(labels)})
        except self._errors() as exc:
            raise SandboxBackendError(f"cannot list volumes: {exc}") from exc
        return [ResourceInfo(str(v.name), dict((v.attrs or {}).get("Labels") or {})) for v in found]


__all__ = [
    "ContainerBackend",
    "ContainerConfig",
    "ContainerInfo",
    "DockerBackend",
    "ResourceInfo",
    "SandboxBackendError",
    "VolumeMount",
]
