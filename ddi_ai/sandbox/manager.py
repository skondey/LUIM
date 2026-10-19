"""Docker-based sandbox manager (task 16.1, 16.2; Req 4.3, 16.1-16.8, 16.12, 21.1).

One sandbox = one learner container plus optional sidecars, all on a private
bridge network and all labelled ``ddi.sandbox=1`` / ``ddi.sandbox.id=<id>`` /
``ddi.expires_at=<unix seconds>``:

* **Network.** A new bridge network per sandbox, ``internal=True`` (no route
  out) unless the spec asks for egress *and* ``sandbox.network_enabled`` is
  true. No ports are published to the host.
* **Limits.** CPU (``nano_cpus``), memory with no extra swap, ``pids_limit``,
  and a size-limited tmpfs-backed workspace volume (the disk limit). Spec
  values are clamped to the ``sandbox`` config section.
* **Security** (learner and registry containers): ``cap_drop=ALL`` with no
  capabilities added back, ``no-new-privileges``, read-only root filesystem
  (writable: ``/workspace`` and a small ``/tmp`` tmpfs), non-root user
  ``1000:1000``, ``--init``. The only mounts are the sandbox's own named
  volumes; host paths and the Docker socket are never mounted (asserted).
* **TTL.** Default 60 minutes. The learner container's main process is
  ``sleep <ttl>``, so it exits on its own; :meth:`SandboxManager.cleanup_expired`
  (the reaper) removes everything whose ``ddi.expires_at`` has passed.
* **Validators** are copied (tar via ``put_archive``) into ``/opt/ddi`` on a
  root-owned volume the learner cannot write, then run as the learner user.

Docker-topic lessons ("push an image to Docker Hub")
----------------------------------------------------
Learners must never push to the real Docker Hub, so the spec can ask for:

* ``registry=True``: a ``registry:2`` sidecar reachable as ``registry:5000``
  on the sandbox network (learners push to ``registry:5000/<name>:<tag>``).
* ``requires_dind=True``: a ``docker:27-dind`` daemon sidecar on the sandbox
  network (alias ``docker``, TLS off on :2375). The learner shell is the
  unprivileged ``docker:27-cli`` image and runs in the daemon's **network
  namespace** (``network_mode=container:<dind id>``), so ports published by
  inner containers (``docker run -p 8080:80 ...``) are reachable as
  ``localhost:8080`` exactly as on a laptop, and ``DOCKER_HOST`` is
  ``tcp://localhost:2375``. The shared namespace keeps the dind container's
  ``/etc/hosts`` / embedded DNS, so ``docker`` and ``registry:5000`` still
  resolve.

**Security tradeoff:** the dind daemon must run ``privileged``. A privileged
container can take over the Docker host, so dind is refused unless
``sandbox.allow_dind`` is true in config. Enable it only on a dedicated,
disposable Docker host (not a workstation with other workloads). Only the
daemon sidecar is privileged, never the learner container.

**Shared network namespace:** the learner shares only the daemon's *network
namespace*, not its privileges, capabilities, PID / IPC / mount namespaces or
filesystem (it keeps ``cap_drop=ALL``, ``no-new-privileges``, a read-only root
filesystem and uid 1000). That namespace is attached solely to the internal
per-sandbox network, so it adds no route out. The learner could already reach
the daemon's unauthenticated API (that is the point of the lesson); sharing
the namespace only adds reachability of the daemon's loopback-bound ports.

**Tools on PATH:** ``PATH`` starts with ``/workspace/.local/bin`` (writable,
uid 1000), so a demo can provide a missing CLI tool (e.g. a ``curl`` shim over
busybox ``wget``) as a starter file without a package manager.

The API is synchronous (the Docker SDK is). From async code call it through
``asyncio.to_thread``.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from ddi_ai.config.schema import SandboxSection
from ddi_ai.sandbox.backend import (
    ContainerBackend,
    ContainerConfig,
    DockerBackend,
    SandboxBackendError,
    VolumeMount,
)
from ddi_ai.sandbox.models import (
    DIND_IMAGE,
    IMAGE_ALLOW_LIST,
    REGISTRY_IMAGE,
    SANDBOX_GID,
    SANDBOX_UID,
    TOOLS_DIR,
    WORKDIR,
    ExecResult,
    SandboxHandle,
    SandboxResources,
    SandboxSpec,
    ValidationResult,
    ValidatorScript,
)
from ddi_ai.sandbox.starter import starter_archive, validator_archive
from ddi_ai.sandbox.validation import TIMEOUT_EXIT_CODES, result_from_exec

logger = logging.getLogger(__name__)

LABEL_SANDBOX = "ddi.sandbox"
LABEL_ID = "ddi.sandbox.id"
LABEL_EXPIRES = "ddi.expires_at"
LABEL_ROLE = "ddi.role"
LABEL_LESSON = "ddi.lesson_id"
LABEL_STUDENT = "ddi.student"  # sha256 prefix, never the raw student id

ROLE_LEARNER = "learner"
ROLE_DIND = "dind"
ROLE_REGISTRY = "registry"

DIND_PORT = 2375
REGISTRY_HOST = "registry:5000"
# The learner shares the dind sidecar's network namespace, so the daemon is on localhost.
DOCKER_HOST_ENV = f"tcp://localhost:{DIND_PORT}"
DOCKER_HOST_ALIAS = f"tcp://docker:{DIND_PORT}"  # still resolvable (sandbox network alias)
LOCAL_BIN = f"{WORKDIR}/.local/bin"
LEARNER_PATH = f"{LOCAL_BIN}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
TMP_TMPFS = "rw,nosuid,nodev,size=64m"
TOOLS_VOLUME_MB = 16
REGISTRY_MEMORY_MB = 256
DIND_MIN_PIDS = 1024
DIND_POLL_SECONDS = 0.5
DIND_PROBE_TIMEOUT_SECONDS = 5
DIND_READY_COMMAND = ("docker", "version", "--format", "{{.Server.Version}}")
FORBIDDEN_MOUNT_MARKERS = ("docker.sock", "/var/run/docker", "\\\\.\\pipe\\docker")

Clock = Callable[[], datetime]


class SandboxError(RuntimeError):
    """A sandbox could not be created or used."""


class SandboxPolicyError(SandboxError):
    """The spec asks for something the configuration does not allow."""


class SandboxCapacityError(SandboxError):
    """``sandbox.max_concurrent`` sandboxes are already running."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _student_label(student_id: str) -> str:
    return hashlib.sha256(student_id.encode("utf-8")).hexdigest()[:16]


KEEPALIVE_ENTRYPOINT = ("/bin/sh", "-c")  # replaces image entrypoints such as alpine/git's `git`


def _keepalive(ttl_seconds: int) -> list[str]:
    # The main process (under --init) sleeps for the TTL, then the container exits by itself.
    return [f"trap 'exit 0' TERM INT; sleep {int(ttl_seconds)} & wait $!"]


class SandboxManager:
    """Create, use, validate and tear down ephemeral sandboxes.

    Args:
        backend: container runtime; defaults to :class:`DockerBackend` (Docker SDK).
        config: the ``sandbox`` config section (limits, TTL, egress, dind policy).
        clock: timezone-aware ``now`` (tests inject a fake clock).
    """

    def __init__(
        self,
        backend: ContainerBackend | None = None,
        config: SandboxSection | None = None,
        *,
        clock: Clock = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.backend: ContainerBackend = backend if backend is not None else DockerBackend()
        self.config = config or SandboxSection()
        self.clock = clock
        self.sleep = sleep  # tests inject a no-op so dind readiness polling is instant
        self._handles: dict[str, SandboxHandle] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------- policy

    def check_policy(self, spec: SandboxSpec) -> None:
        """Raise :class:`SandboxPolicyError` when config forbids what the spec needs."""
        if spec.image not in IMAGE_ALLOW_LIST.get(spec.environment, ()):
            raise SandboxPolicyError(f"image {spec.image!r} is not allowed for {spec.environment!r}")
        if spec.requires_dind and not self.config.allow_dind:
            raise SandboxPolicyError(
                "this sandbox needs Docker-in-Docker (a privileged daemon container); "
                "set sandbox.allow_dind: true only on a dedicated Docker host"
            )
        if spec.allow_egress and not self.config.network_enabled:
            raise SandboxPolicyError(
                "this sandbox asks for outbound network but sandbox.network_enabled is false "
                "(set DDI__SANDBOX__NETWORK_ENABLED=true to allow it)"
            )

    def effective_resources(self, spec: SandboxSpec) -> SandboxResources:
        """Spec resources clamped to the configured ceilings."""
        r, c = spec.resources, self.config
        return SandboxResources(
            cpus=min(r.cpus, c.cpu_limit),
            memory_mb=min(r.memory_mb, c.memory_mb),
            disk_mb=min(r.disk_mb, c.disk_mb),
            pids_limit=min(r.pids_limit, c.pids_limit),
        )

    def effective_ttl_seconds(self, spec: SandboxSpec) -> int:
        return min(spec.ttl_seconds, self.config.ttl_seconds)

    # ------------------------------------------------------------- create

    def create_sandbox(self, spec: SandboxSpec, *, student_id: str = "anonymous") -> SandboxHandle:
        """Start an isolated sandbox for ``spec`` and copy its starter files in.

        On any failure everything created so far is removed again.
        """
        self.check_policy(spec)
        running = [
            c for c in self.backend.list_containers({LABEL_SANDBOX: "1", LABEL_ROLE: ROLE_LEARNER})
            if c.status in ("created", "running", "restarting")
        ]
        if len(running) >= self.config.max_concurrent:
            raise SandboxCapacityError(
                f"{len(running)} sandboxes already running (sandbox.max_concurrent={self.config.max_concurrent})"
            )

        sandbox_id = secrets.token_hex(6)
        now = self.clock()
        ttl = self.effective_ttl_seconds(spec)
        expires = now + timedelta(seconds=ttl)
        res = self.effective_resources(spec)
        labels = {
            LABEL_SANDBOX: "1",
            LABEL_ID: sandbox_id,
            LABEL_EXPIRES: str(int(expires.timestamp())),
            LABEL_LESSON: spec.lesson_id,
            LABEL_STUDENT: _student_label(student_id),
        }
        prefix = f"ddi-sbx-{sandbox_id}"
        network = prefix
        ws_volume, tools_volume = f"{prefix}-ws", f"{prefix}-tools"
        volumes: list[str] = []
        sidecars: dict[str, str] = {}

        try:
            for image in self._images(spec):
                self.backend.ensure_image(image)
            self.backend.create_network(network, internal=not spec.allow_egress, labels=labels)
            self.backend.create_volume(
                ws_volume,
                labels=labels,
                driver_opts={
                    "type": "tmpfs",
                    "device": "tmpfs",
                    "o": f"size={res.disk_mb}m,uid={SANDBOX_UID},gid={SANDBOX_GID},mode=0755",
                },
            )
            volumes.append(ws_volume)
            self.backend.create_volume(
                tools_volume,
                labels=labels,
                driver_opts={"type": "tmpfs", "device": "tmpfs", "o": f"size={TOOLS_VOLUME_MB}m,uid=0,gid=0,mode=0755"},
            )
            volumes.append(tools_volume)

            if spec.registry:
                sidecars[ROLE_REGISTRY] = self.backend.run_container(
                    self.registry_config(prefix, network, labels, res)
                )
            if spec.requires_dind:
                dind_volume = f"{prefix}-dind"
                self.backend.create_volume(dind_volume, labels=labels)
                volumes.append(dind_volume)
                sidecars[ROLE_DIND] = self.backend.run_container(
                    self.dind_config(prefix, network, labels, res, dind_volume, registry=spec.registry)
                )

            learner = self.learner_config(
                spec, prefix, network, labels, res, ttl, ws_volume, tools_volume,
                dind_container=sidecars.get(ROLE_DIND),
            )
            container_id = self.backend.run_container(learner)
            if spec.starter_files:
                self.backend.put_archive(container_id, WORKDIR, starter_archive(spec.starter_files))
            if spec.requires_dind:
                self.wait_for_dind(container_id)
        except Exception:
            logger.exception("sandbox %s for %s failed to start; rolling back", sandbox_id, spec.lesson_id)
            self.teardown_by_id(sandbox_id)
            raise

        handle = SandboxHandle(
            sandbox_id=sandbox_id,
            lesson_id=spec.lesson_id,
            container_id=container_id,
            container_name=learner.name,
            network_name=network,
            volumes=volumes,
            created_at=now,
            expires_at=expires,
            spec=spec,
            sidecars=sidecars,
        )
        with self._lock:
            self._handles[sandbox_id] = handle
        logger.info("sandbox %s started for %s (expires %s)", sandbox_id, spec.lesson_id, expires.isoformat())
        return handle

    def wait_for_dind(self, learner_id: str) -> None:
        """Poll ``docker version`` in the learner until the dind daemon answers.

        Polls every :data:`DIND_POLL_SECONDS` up to ``sandbox.dind_ready_timeout_seconds``;
        raises :class:`SandboxError` when the daemon never becomes reachable
        (the caller tears the sandbox down).
        """
        timeout = self.config.dind_ready_timeout_seconds
        attempts = max(1, math.ceil(timeout / DIND_POLL_SECONDS))
        for attempt in range(attempts):
            try:
                result = self.backend.exec(
                    learner_id,
                    DIND_READY_COMMAND,
                    environment={"DOCKER_HOST": DOCKER_HOST_ENV},
                    timeout=DIND_PROBE_TIMEOUT_SECONDS,
                )
                if result.exit_code == 0 and not result.timed_out and result.stdout.strip():
                    return
            except Exception:  # backend hiccup while dockerd boots: keep polling
                logger.debug("dind readiness probe failed", exc_info=True)
            if attempt < attempts - 1:
                self.sleep(DIND_POLL_SECONDS)
        raise SandboxError(f"Docker-in-Docker daemon did not become ready within {timeout:g}s")

    @staticmethod
    def _images(spec: SandboxSpec) -> list[str]:
        images = [spec.image]
        if spec.registry:
            images.append(REGISTRY_IMAGE)
        if spec.requires_dind:
            images.append(DIND_IMAGE)
        return images

    # ------------------------------------------------- container configs

    def learner_config(
        self,
        spec: SandboxSpec,
        prefix: str,
        network: str,
        labels: Mapping[str, str],
        res: SandboxResources,
        ttl_seconds: int,
        ws_volume: str,
        tools_volume: str,
        *,
        dind_container: str | None = None,
    ) -> ContainerConfig:
        env = {"HOME": WORKDIR, "TERM": "xterm-256color", "LANG": "C.UTF-8", "PATH": LEARNER_PATH}
        network_mode: str | None = None
        if spec.requires_dind:
            if not dind_container:
                raise SandboxError("a Docker-in-Docker sandbox needs the dind sidecar before the learner")
            env["DOCKER_HOST"] = DOCKER_HOST_ENV
            # Share the daemon's netns (not its privileges): published ports are on localhost.
            network_mode = f"container:{dind_container}"
        if spec.registry:
            env["DDI_REGISTRY"] = REGISTRY_HOST
        config = ContainerConfig(
            name=prefix,
            image=spec.image,
            network=network,  # informational when network_mode is set
            network_mode=network_mode,
            labels={**labels, LABEL_ROLE: ROLE_LEARNER},
            entrypoint=KEEPALIVE_ENTRYPOINT,
            command=_keepalive(ttl_seconds),
            user=f"{SANDBOX_UID}:{SANDBOX_GID}",
            working_dir=WORKDIR,
            environment=env,
            hostname=None if network_mode else "sandbox",
            mounts=(VolumeMount(ws_volume, WORKDIR), VolumeMount(tools_volume, TOOLS_DIR)),
            tmpfs={"/tmp": TMP_TMPFS},
            cpus=res.cpus,
            memory_mb=res.memory_mb,
            pids_limit=res.pids_limit,
            cap_drop=("ALL",),
            cap_add=(),
            security_opt=("no-new-privileges:true",),
            read_only=spec.read_only_rootfs,
            privileged=False,
        )
        self._check_mounts(config)
        return config

    def registry_config(
        self, prefix: str, network: str, labels: Mapping[str, str], res: SandboxResources
    ) -> ContainerConfig:
        config = ContainerConfig(
            name=f"{prefix}-registry",
            image=REGISTRY_IMAGE,
            network=network,
            network_aliases=("registry",),
            labels={**labels, LABEL_ROLE: ROLE_REGISTRY},
            environment={"REGISTRY_STORAGE_DELETE_ENABLED": "true"},
            # Image layers live in a size-limited tmpfs; gone at teardown.
            tmpfs={"/var/lib/registry": f"rw,nosuid,nodev,size={res.disk_mb}m", "/tmp": TMP_TMPFS},
            cpus=min(0.5, res.cpus),
            memory_mb=min(REGISTRY_MEMORY_MB, res.memory_mb),
            pids_limit=128,
            cap_drop=("ALL",),  # binds :5000 (>1024), needs no capabilities
            security_opt=("no-new-privileges:true",),
            read_only=True,
            privileged=False,
        )
        self._check_mounts(config)
        return config

    def dind_config(
        self,
        prefix: str,
        network: str,
        labels: Mapping[str, str],
        res: SandboxResources,
        data_volume: str,
        *,
        registry: bool,
    ) -> ContainerConfig:
        if not self.config.allow_dind:  # defence in depth, check_policy already refused
            raise SandboxPolicyError("Docker-in-Docker is disabled (sandbox.allow_dind: false)")
        # With DOCKER_TLS_CERTDIR="" the image's entrypoint starts dockerd on
        # unix socket + tcp://0.0.0.0:2375 without TLS (reachable only on the
        # internal sandbox network). Extra flags are appended to dockerd.
        args = [f"--insecure-registry={REGISTRY_HOST}"] if registry else None
        config = ContainerConfig(
            name=f"{prefix}-dind",
            image=DIND_IMAGE,
            network=network,
            network_aliases=("docker",),
            labels={**labels, LABEL_ROLE: ROLE_DIND},
            command=args,  # appended to dockerd by the image's dockerd-entrypoint.sh
            environment={"DOCKER_TLS_CERTDIR": ""},
            mounts=(VolumeMount(data_volume, "/var/lib/docker"),),
            cpus=res.cpus,
            memory_mb=res.memory_mb,
            pids_limit=max(DIND_MIN_PIDS, res.pids_limit),
            cap_drop=(),
            security_opt=(),
            read_only=False,
            # SECURITY TRADEOFF: dockerd needs a privileged container. Gated by
            # sandbox.allow_dind; the learner container itself stays unprivileged.
            privileged=True,
        )
        self._check_mounts(config)
        return config

    @staticmethod
    def _check_mounts(config: ContainerConfig) -> None:
        """Only this sandbox's named volumes; never host paths or the Docker socket."""
        for m in config.mounts:
            src = m.source.replace("\\", "/")
            if not src.startswith("ddi-sbx-") or "/" in src or ":" in src:
                raise SandboxPolicyError(f"refusing mount source {m.source!r}: only sandbox volumes are allowed")
            if any(marker in m.source for marker in FORBIDDEN_MOUNT_MARKERS):
                raise SandboxPolicyError("refusing to mount the Docker socket")

    # ---------------------------------------------------------------- use

    def get(self, sandbox_id: str) -> SandboxHandle | None:
        with self._lock:
            return self._handles.get(sandbox_id)

    def exec(
        self,
        handle: SandboxHandle,
        command: str | Sequence[str],
        *,
        timeout: float = 30,
        user: str | None = None,
        workdir: str | None = None,
    ) -> ExecResult:
        """Run a command in the learner container (as the sandbox user).

        A string runs through ``sh -c``. The command is wrapped in the
        in-container ``timeout`` utility; ``timed_out`` is set when it fired.
        """
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        argv = ["/bin/sh", "-c", command] if isinstance(command, str) else list(command)
        if not argv:
            raise ValueError("command must not be empty")
        seconds = max(1, int(round(timeout)))
        wrapped = ["timeout", str(seconds), *argv]
        run = self.backend.exec(
            handle.container_id,
            wrapped,
            user=user or f"{SANDBOX_UID}:{SANDBOX_GID}",
            workdir=workdir or handle.workdir,
            timeout=seconds,
        )
        if not run.timed_out and run.exit_code in TIMEOUT_EXIT_CODES and run.duration_seconds >= seconds * 0.9:
            run = ExecResult(run.stdout, run.stderr, run.exit_code, run.duration_seconds, timed_out=True)
        return run

    def copy_files(self, handle: SandboxHandle, archive: bytes, path: str = WORKDIR) -> None:
        """Extract an in-memory tar into the learner container (e.g. reset to the starter state)."""
        self.backend.put_archive(handle.container_id, path, archive)

    def reset_starter_files(self, handle: SandboxHandle) -> None:
        """Re-copy the starter files (Req 16.14). Files the learner added are left alone."""
        if handle.spec.starter_files:
            self.copy_files(handle, starter_archive(handle.spec.starter_files))

    def validate_completion(
        self, handle: SandboxHandle, validator: ValidatorScript | str | None = None
    ) -> ValidationResult:
        """Copy a validator into the sandbox, run it and parse its JSON strictly.

        ``validator`` is a script, a validator id from the spec, or None for the
        spec's first validator. Malformed output, a non-zero exit with
        ``passed: true``, and timeouts all yield ``passed=False``.
        """
        if validator is None:
            script = handle.spec.validators[0]
        elif isinstance(validator, str):
            script = handle.spec.validator(validator)
        else:
            script = validator
        try:
            self.backend.put_archive(handle.container_id, TOOLS_DIR, validator_archive(script))
            run = self.exec(
                handle,
                [script.interpreter, f"{TOOLS_DIR}/validators/{script.filename}"],
                timeout=script.timeout_seconds,
            )
        except SandboxBackendError as exc:
            return ValidationResult(validator_id=script.id, passed=False, error=f"could not run validator: {exc}")
        return result_from_exec(script.id, run, timeout_seconds=script.timeout_seconds)

    # ----------------------------------------------------------- teardown

    def teardown_sandbox(self, handle_or_id: SandboxHandle | str) -> bool:
        """Stop and remove the containers, volumes and network of one sandbox."""
        sandbox_id = handle_or_id if isinstance(handle_or_id, str) else handle_or_id.sandbox_id
        return self.teardown_by_id(sandbox_id)

    def teardown_by_id(self, sandbox_id: str) -> bool:
        """Label-driven teardown, so it also works for sandboxes this process did not create."""
        selector = {LABEL_SANDBOX: "1", LABEL_ID: sandbox_id}
        removed = False
        try:
            containers = self.backend.list_containers(selector)
            # Learner first (it depends on the sidecars), then sidecars.
            containers.sort(key=lambda c: 0 if c.labels.get(LABEL_ROLE) == ROLE_LEARNER else 1)
            for c in containers:
                self.backend.stop_container(c.id, timeout=5)
                removed |= self.backend.remove_container(c.id)
            for v in self.backend.list_volumes(selector):
                removed |= self.backend.remove_volume(v.name)
            for n in self.backend.list_networks(selector):
                removed |= self.backend.remove_network(n.name)
        except SandboxBackendError as exc:
            logger.warning("teardown of sandbox %s incomplete: %s", sandbox_id, exc)
        with self._lock:
            self._handles.pop(sandbox_id, None)
        if removed:
            logger.info("sandbox %s torn down", sandbox_id)
        return removed

    def cleanup_expired(self, now: datetime | None = None) -> list[str]:
        """Reaper: tear down every sandbox whose ``ddi.expires_at`` has passed.

        Looks at containers, volumes and networks, so half-removed sandboxes
        (e.g. after a crash) are cleaned up too. Returns the sandbox ids removed.
        """
        now_ts = (now or self.clock()).timestamp()
        selector = {LABEL_SANDBOX: "1"}
        labels: list[Mapping[str, str]] = []
        for lister in (self.backend.list_containers, self.backend.list_volumes, self.backend.list_networks):
            try:
                labels += [item.labels for item in lister(selector)]
            except SandboxBackendError as exc:
                logger.warning("reaper could not list sandbox resources: %s", exc)
        expired: list[str] = []
        for lab in labels:
            sid = lab.get(LABEL_ID)
            try:
                expires = float(lab.get(LABEL_EXPIRES, ""))
            except ValueError:
                expires = 0.0  # unparsable expiry: treat as expired (fail safe)
            if sid and expires <= now_ts and sid not in expired:
                expired.append(sid)
        for sid in expired:
            self.teardown_by_id(sid)
        return expired

    def start_reaper(self, interval_seconds: float = 60.0) -> threading.Event:
        """Run :meth:`cleanup_expired` in a daemon thread; set the returned event to stop it."""
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(interval_seconds):
                try:
                    self.cleanup_expired()
                except Exception:  # keep the reaper alive
                    logger.exception("sandbox reaper failed")

        threading.Thread(target=loop, name="ddi-sandbox-reaper", daemon=True).start()
        return stop


__all__ = [
    "DOCKER_HOST_ALIAS",
    "DOCKER_HOST_ENV",
    "LEARNER_PATH",
    "LOCAL_BIN",
    "LABEL_EXPIRES",
    "LABEL_ID",
    "LABEL_ROLE",
    "LABEL_SANDBOX",
    "REGISTRY_HOST",
    "SandboxCapacityError",
    "SandboxError",
    "SandboxManager",
    "SandboxPolicyError",
]
