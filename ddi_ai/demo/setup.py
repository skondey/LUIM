"""Off-camera demo setup: placeholders, substitutions, egress detection, plan validation.

A demo's on-camera commands often assume state a fresh sandbox does not have:
an image that was "built earlier", a running container to ``docker stop``, a
``compose.yaml``, or a literal ``IMAGE`` placeholder from the scriptwriter.
A :class:`DemoSetupPlan` makes them succeed for real:

* ``setup_commands`` run in the sandbox *before* recording (not in the cast);
* ``teardown_commands`` run after recording (best effort, not in the cast);
* ``starter_files`` are written into ``/workspace`` when the sandbox starts;
* ``substitutions`` replace placeholder tokens with concrete names in the
  recorded commands (and in the lesson script, see the Demo Engineer).

Everything here is deterministic (no LLM): placeholder detection
(:func:`find_placeholders`), :func:`apply_substitutions`, egress detection
(:func:`egress_reasons`), the "failing-prone" heuristic (:func:`setup_reasons`)
and the safety check of a generated plan (:func:`validate_plan`).
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Mapping, Sequence

from pydantic import BaseModel, Field

from ddi_ai.models.base import DomainModel
from ddi_ai.sandbox.models import MAX_FILE_BYTES, safe_relative_path
from ddi_ai.sandbox.validation import INTERNAL_HOSTS, lint_script

MAX_SETUP_COMMANDS = 15
MAX_SETUP_COMMAND_CHARS = 2000
MAX_SETUP_FILES = 10
NETWORK_HINT = "needs outbound network: set DDI__SANDBOX__NETWORK_ENABLED=true"
# Small, pinned images the planner is asked to prefer.
RECOMMENDED_IMAGES = ("nginx:1.27-alpine", "alpine:3.20", "busybox:1.36")

_LOCAL_REGISTRIES = ("registry:5000/", "localhost:5000/", "127.0.0.1:5000/")
_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$")


class SetupRejected(ValueError):
    """A generated setup plan failed the safety / consistency checks (reasons in ``args[0]``)."""


# ================================================================ plan


class DemoSetupDraft(BaseModel):
    """What the model returns (lenient; checked by :func:`validate_plan`)."""

    setup_commands: list[str] = Field(default_factory=list)
    teardown_commands: list[str] = Field(default_factory=list)
    starter_files: dict[str, str] = Field(default_factory=dict)
    substitutions: dict[str, str] = Field(default_factory=dict)
    notes: str = ""


class DemoSetupPlan(DomainModel):
    """Validated off-camera setup for one demo."""

    setup_commands: list[str] = Field(default_factory=list)
    teardown_commands: list[str] = Field(default_factory=list)
    starter_files: dict[str, str] = Field(default_factory=dict)  # workspace-relative path -> content
    substitutions: dict[str, str] = Field(default_factory=dict)  # placeholder -> concrete value
    notes: str = ""

    @property
    def empty(self) -> bool:
        return not (self.setup_commands or self.teardown_commands or self.starter_files or self.substitutions)


# ================================================================ tokens


_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_ANGLE = re.compile(r"<[A-Za-z][A-Za-z0-9_.-]*>")
_CURLY = re.compile(r"\{\{\s*[A-Za-z_][A-Za-z0-9_-]*\s*\}\}")
_YOUR = re.compile(r"(?<![A-Za-z0-9_./-])your[-_][A-Za-z0-9][A-Za-z0-9_.-]*(?::[A-Za-z0-9_.-]+)?")
_MY = re.compile(r"(?<![A-Za-z0-9_./-])my[-_][A-Za-z0-9][A-Za-z0-9_-]*(?::[A-Za-z0-9_.-]+)?")
_LITERAL_TAG = re.compile(r"(?<![A-Za-z0-9_./-])[a-z0-9][a-z0-9._/-]*:tag\b")
_CAPS = re.compile(r"^[A-Z][A-Z0-9_]+$")
_SPLIT = re.compile(r"[\s;|&()]+")
_COMPONENT = re.compile(r"[/:@~^,]")
_NO_SCAN_TOOLS = frozenset({"echo", "printf"})
# ALLCAPS words that are real syntax, not placeholders.
_CAPS_ALLOWED = frozenset(
    {
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "EOF", "END", "PATH", "HOME", "USER",
        "PWD", "SHELL", "TERM", "LANG", "FROM", "RUN", "CMD", "COPY", "ADD", "ENV", "ARG", "EXPOSE", "WORKDIR",
        "ENTRYPOINT", "VOLUME", "LABEL", "HEALTHCHECK", "ONBUILD", "STOPSIGNAL", "OK", "README", "LICENSE",
        "JSON", "YAML", "HTTP", "HTTPS", "TCP", "UDP", "SIGTERM", "SIGKILL", "SIGINT", "SIGHUP", "SIGQUIT",
        "SIGUSR1", "SIGUSR2", "AND", "OR", "NOT", "NULL", "TRUE", "FALSE", "SELECT", "INSERT", "UPDATE",
        "CREATE", "TABLE", "WHERE", "VALUES", "INTO", "DROP", "ALTER", "JOIN", "ORDER", "BY", "GROUP", "LIMIT",
        "ORIG_HEAD", "FETCH_HEAD", "MERGE_HEAD", "UTF", "ASCII",
    }
)
_DEFINES = (
    re.compile(r"(?:^|\s)(?:-t|--tag|--name)(?:\s+|=)(\S+)"),
    re.compile(r"\bdocker\s+(?:image\s+)?tag\s+\S+\s+(\S+)"),
    re.compile(r"\bdocker\s+(?:network|volume)\s+create\s+(?:-\S+\s+)*([^\s-]\S*)"),
    re.compile(r"\bdocker\s+(?:container\s+)?commit\s+\S+\s+(\S+)"),
    re.compile(r"\bgit\s+(?:checkout\s+-b|switch\s+-c|branch)\s+(\S+)"),
    re.compile(r"\b(?:mkdir|touch)\s+(?:-\S+\s+)*([^\s-]\S*)"),
    re.compile(r">\s*([A-Za-z0-9_./-]+)"),
)


def _strip_quotes(text: str) -> str:
    return _QUOTED.sub(" ", text)


def _tool(command: str) -> str:
    words = command.split()
    while words and (words[0] == "sudo" or "=" in words[0]):
        words = words[1:]
    return words[0].lower() if words else ""


def defined_names(commands: Iterable[str]) -> set[str]:
    """Names created by these commands (image tags, container / network / volume names, files)."""
    names: set[str] = set()
    for command in commands:
        for pattern in _DEFINES:
            for value in pattern.findall(command):
                value = value.strip("'\"")
                if value:
                    names.add(value)
                    if ":" in value.rsplit("/", 1)[-1]:
                        names.add(value.rsplit(":", 1)[0])
    return names


def find_placeholders(command: str, defined: Iterable[str] = ()) -> list[str]:
    """Placeholder tokens in one command, in order of appearance (no duplicates).

    Detected: ALLCAPS words used as arguments (``IMAGE``, ``CONTAINER_ID``, the
    parts of ``IMAGE:TAG``), ``<name>``, ``{{name}}`` (not Go templates such as
    ``{{.Names}}``), ``your-*`` and ``*:tag``, and ``my-*`` names no earlier
    command defined. Quoted strings and ``echo`` / ``printf`` are not scanned.
    """
    if _tool(command) in _NO_SCAN_TOOLS:
        return []
    known = set(defined)
    # `docker build -t my-image:tag .` defines the name it mentions; `--name NAME` does not make NAME real.
    soft_known = known | defined_names([command])
    text = _strip_quotes(command)
    found: list[str] = []

    def add(token: str, names: set[str]) -> None:
        base = token.rsplit(":", 1)[0] if ":" in token else token
        if token not in found and token not in names and base not in names:
            found.append(token)

    for pattern in (_ANGLE, _CURLY, _YOUR):
        for match in pattern.finditer(text):
            add(match.group(0), known)
    for pattern in (_LITERAL_TAG, _MY):
        for match in pattern.finditer(text):
            add(match.group(0), soft_known)
    for token in _SPLIT.split(text):
        if not token or token.startswith("$") or "<" in token or "{" in token:
            continue
        if token.startswith("-") and "=" not in token:  # flags; `--name=NAME` keeps its value
            continue
        if "=" in token:
            token = token.rsplit("=", 1)[1]
        for part in _COMPONENT.split(token):
            if _CAPS.match(part) and part not in _CAPS_ALLOWED:
                add(part, known)
    # angle / curly matches may also have produced ALLCAPS parts inside them; drop those
    return [t for t in found if not any(t != o and t in o and o.startswith(("<", "{")) for o in found)]


def scan_placeholders(commands: Sequence[str], setup: Sequence[str] = ()) -> dict[int, list[str]]:
    """``{command index: placeholders}`` for commands that have any (names defined earlier excluded)."""
    defined = defined_names(setup)
    out: dict[int, list[str]] = {}
    for i, command in enumerate(commands):
        found = find_placeholders(command, defined)
        if found:
            out[i] = found
        defined |= defined_names([command])
    return out


def all_placeholders(commands: Sequence[str], setup: Sequence[str] = ()) -> list[str]:
    seen: list[str] = []
    for tokens in scan_placeholders(commands, setup).values():
        seen += [t for t in tokens if t not in seen]
    return seen


def _sub_pattern(key: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_$-])" + re.escape(key) + r"(?![A-Za-z0-9_-])")


def apply_substitutions(command: str, substitutions: Mapping[str, str]) -> str:
    """Replace each placeholder token (longest first, whole tokens only)."""
    for key in sorted(substitutions, key=len, reverse=True):
        command = _sub_pattern(key).sub(lambda _m, v=substitutions[key]: v, command)
    return command


# ================================================================ docker parsing

_RUN_VALUE_OPTS = frozenset(
    {
        "-p", "--publish", "-e", "--env", "--env-file", "-v", "--volume", "--mount", "--name", "--network",
        "--net", "-w", "--workdir", "-u", "--user", "-l", "--label", "--label-file", "--restart", "-m",
        "--memory", "--memory-swap", "--cpus", "--cpu-shares", "-c", "-h", "--hostname", "--platform",
        "--add-host", "--entrypoint", "--cap-add", "--cap-drop", "--log-driver", "--log-opt", "--pull",
        "--expose", "--link", "--dns", "--device", "--ulimit", "--health-cmd", "--health-interval",
        "--stop-signal", "--tmpfs", "--shm-size", "--pid", "--ipc", "--security-opt", "--cidfile", "--gpus",
        "--runtime", "--volumes-from", "--network-alias", "--ip", "--attach", "-a", "--stop-timeout",
    }
)
_SHORT_VALUE_LETTERS = set("pevwulmhca")
_DOCKER_GLOBAL_VALUE_OPTS = frozenset({"-H", "--host", "--context", "-c", "--config", "-l", "--log-level"})
_BUILD_VALUE_OPTS = frozenset(
    {"-t", "--tag", "-f", "--file", "--build-arg", "--target", "--platform", "--label", "--network",
     "--progress", "--cache-from", "--secret", "--ssh", "-o", "--output", "--iidfile"}
)
_COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
_FROM = re.compile(r"^[ \t]*FROM[ \t]+(?:--\S+[ \t]+)*(\S+)(?:[ \t]+AS[ \t]+(\S+))?", re.I | re.M)
_COMPOSE_IMAGE = re.compile(r"^[ \t]*image:[ \t]*[\"']?([^\s\"'#]+)", re.M)
_COMPOSE_BUILD = re.compile(r"^\s*build:", re.M)
_OFFICIAL = frozenset(
    {
        "nginx", "alpine", "busybox", "ubuntu", "debian", "node", "python", "redis", "postgres", "mysql",
        "httpd", "hello-world", "golang", "mongo", "traefik", "registry", "memcached", "rabbitmq", "centos",
        "fedora", "openjdk", "eclipse-temurin", "php", "ruby", "wordpress", "mariadb", "caddy", "haproxy",
        "docker", "nginxdemos/hello", "rust", "bash", "amazonlinux", "gcc",
    }
)
_DOCKER_REFS = frozenset(
    {
        "stop", "start", "restart", "rm", "logs", "exec", "inspect", "kill", "pause", "unpause", "port", "cp",
        "commit", "attach", "top", "stats", "rename", "wait", "update", "diff", "export",
    }
)
_IMAGE_REFS = frozenset({"rmi", "tag", "push", "save", "history"})
_CREATING_TOOLS = frozenset({"echo", "printf", "touch", "mkdir", "cp", "mv", "tee", "cat>"})
_FILE_ARG = re.compile(r"^[A-Za-z0-9_./-]*[A-Za-z0-9_-]\.(?:py|js|mjs|ts|json|ya?ml|html|txt|sh|md|csv|sql|toml|cfg|ini|conf|env|db)$")


def _split_simple(command: str) -> list[list[str]]:
    """Simple commands of a line (split on ``&&``, ``||``, ``;``, ``|``), tokenized."""
    out: list[list[str]] = []
    for part in re.split(r"&&|\|\||;|\|", command):
        try:
            tokens = shlex.split(part, comments=False, posix=True)
        except ValueError:
            tokens = part.split()
        while tokens and (tokens[0] == "sudo" or ("=" in tokens[0] and not tokens[0].startswith("-"))):
            tokens = tokens[1:]
        if tokens:
            out.append(tokens)
    return out


def _docker_args(tokens: Sequence[str]) -> list[str] | None:
    """Arguments after ``docker`` (global options skipped); ``docker-compose`` -> ``compose ...``."""
    if not tokens:
        return None
    head = tokens[0].lower()
    if head == "docker-compose":
        return ["compose", *tokens[1:]]
    if head != "docker":
        return None
    rest = list(tokens[1:])
    while rest and rest[0].startswith("-"):
        opt = rest.pop(0)
        if opt in _DOCKER_GLOBAL_VALUE_OPTS and rest:
            rest.pop(0)
    return rest


def _positionals(args: Sequence[str], value_opts: frozenset[str], short_letters: set[str] | None = None) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out += list(args[i + 1:])
            break
        if a.startswith("-") and len(a) > 1:
            if "=" in a:
                i += 1
                continue
            takes = a in value_opts or (
                short_letters is not None and not a.startswith("--") and len(a) > 2 and a[-1] in short_letters
            )
            i += 2 if takes else 1
            continue
        out.append(a)
        i += 1
    return out


def run_image(args: Sequence[str]) -> str | None:
    """Image of ``docker run|create <args>`` (first positional after the options)."""
    pos = _positionals(args, _RUN_VALUE_OPTS, _SHORT_VALUE_LETTERS)
    return pos[0] if pos else None


def _option_values(args: Sequence[str], names: Iterable[str]) -> list[str]:
    names = set(names)
    out: list[str] = []
    for i, a in enumerate(args):
        if a in names and i + 1 < len(args):
            out.append(args[i + 1])
        elif "=" in a and a.split("=", 1)[0] in names:
            out.append(a.split("=", 1)[1])
    return out


def is_local_image(ref: str, local: Iterable[str] = ()) -> bool:
    if ref.lower() == "scratch" or ref.startswith(_LOCAL_REGISTRIES):
        return True
    known = set(local)
    known |= {_image_base(name) for name in known}
    return ref in known or _image_base(ref) in known


def _image_base(ref: str) -> str:
    """``name`` of ``name:tag`` (a registry port is not a tag)."""
    return ref.rsplit(":", 1)[0] if ":" in ref.rsplit("/", 1)[-1] else ref


def is_pinned(ref: str) -> bool:
    """``name:tag`` with a tag other than ``latest`` (or a digest)."""
    if "@sha256:" in ref:
        return True
    last = ref.rsplit("/", 1)[-1]
    return ":" in last and last.rsplit(":", 1)[1] not in ("", "latest")


def _norm(path: str) -> str:
    try:
        return safe_relative_path(path)
    except ValueError:
        return path.strip().lstrip("./")


def _dockerfile_for(args: Sequence[str]) -> str:
    files = _option_values(args, ("-f", "--file"))
    pos = _positionals(args, _BUILD_VALUE_OPTS)
    context = pos[-1] if pos else "."
    if files:
        return _norm(files[0])
    ctx = "" if context in (".", "./") else _norm(context).rstrip("/") + "/"
    return f"{ctx}Dockerfile"


def _from_images(content: str) -> tuple[list[str], set[str]]:
    images, stages = [], set()
    for image, stage in _FROM.findall(content):
        images.append(image)
        if stage:
            stages.add(stage)
    return images, stages


def egress_reasons(
    commands: Sequence[str], files: Mapping[str, str] | None = None
) -> list[str]:
    """Why these commands (setup + on-camera, in run order) need outbound network. Empty = none."""
    files = {_norm(k): v for k, v in (files or {}).items()}
    local: set[str] = set()
    reasons: list[str] = []

    def need(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    def check_dockerfile(path: str, what: str) -> None:
        content = files.get(path)
        if content is None:
            need(f"`{what}` uses a Dockerfile that is not in the workspace (its base image would be pulled)")
            return
        images, stages = _from_images(content)
        for image in images:
            if image not in stages and not is_local_image(image, local):
                need(f"`{what}` pulls base image {image}")

    for command in commands:
        for tokens in _split_simple(command):
            shown = " ".join(tokens)[:80]
            args = _docker_args(tokens)
            if args is not None:
                if not args:
                    continue
                sub = args[0]
                rest = args[1:]
                if sub in ("container", "image", "buildx") and rest:
                    sub, rest = rest[0], rest[1:]
                if sub == "pull":
                    pos = _positionals(rest, frozenset({"--platform"}))
                    if pos and not is_local_image(pos[0], local):
                        need(f"`{shown}` pulls {pos[0]}")
                elif sub in ("run", "create"):
                    image = run_image(rest)
                    if image and not is_local_image(image, local):
                        need(f"`{shown}` pulls {image}")
                elif sub == "build":
                    check_dockerfile(_dockerfile_for(rest), shown)
                    local.update(_option_values(rest, ("-t", "--tag")))
                elif sub == "tag":
                    pos = _positionals(rest, frozenset())
                    if len(pos) >= 2:
                        local.add(pos[1])
                elif sub == "compose":
                    compose_sub = next((a for a in _positionals(rest, frozenset({"-f", "--file", "-p", "--project-name"}))), "")
                    if compose_sub in ("up", "pull", "build", "run", "create"):
                        compose = next((files[f] for f in _COMPOSE_FILES if f in files), None)
                        if compose is None:
                            need(f"`{shown}` without a compose file in the workspace (images would be pulled)")
                            continue
                        for image in _COMPOSE_IMAGE.findall(compose):
                            if not is_local_image(image, local):
                                need(f"`{shown}` pulls {image}")
                        if _COMPOSE_BUILD.search(compose):
                            dockerfiles = [p for p in files if p.rsplit("/", 1)[-1] == "Dockerfile"]
                            if not dockerfiles:
                                need(f"`{shown}` builds without a Dockerfile in the workspace")
                            for path in dockerfiles:
                                check_dockerfile(path, shown)
                continue
            tool = tokens[0].lower()
            rest = tokens[1:]
            if tool in ("apt", "apt-get") and "install" in rest:
                need(f"`{shown}` installs packages")
            elif tool == "apk" and "add" in rest:
                need(f"`{shown}` installs packages")
            elif tool in ("pip", "pip3") and "install" in rest and "--no-index" not in rest:
                need(f"`{shown}` installs packages")
            elif tool in ("python", "python3") and rest[:3] == ["-m", "pip", "install"] and "--no-index" not in rest:
                need(f"`{shown}` installs packages")
            elif tool in ("npm", "pnpm") and rest[:1] and rest[0] in ("install", "i", "ci", "add"):
                need(f"`{shown}` installs packages")
            elif tool == "yarn" and (not rest or rest[0] in ("add", "install")):
                need(f"`{shown}` installs packages")
            elif tool == "git" and rest[:1] == ["clone"] and any("://" in a or "@" in a for a in rest[1:]):
                need(f"`{shown}` clones over the network")
            elif tool in ("curl", "wget"):
                hosts = {m.lower() for m in re.findall(r"://(?:[^@/\s]*@)?([^/:\s?#]+)", " ".join(rest))}
                if hosts - INTERNAL_HOSTS:
                    need(f"`{shown}` contacts {', '.join(sorted(hosts - INTERNAL_HOSTS))}")
    return reasons


# ================================================================ failing-prone


def setup_reasons(commands: Sequence[str], starter_paths: Iterable[str] = ()) -> list[str]:
    """Why these on-camera commands probably fail in a fresh sandbox (empty = they look self-contained).

    Placeholders; docker commands referring to containers / images / networks
    nobody created earlier; ``docker build`` / ``compose`` without the files;
    and file arguments that are neither starter files nor created earlier.
    """
    starters = {_norm(p) for p in starter_paths}
    starter_names = starters | {p.rsplit("/", 1)[-1] for p in starters}
    reasons: list[str] = []
    for i, tokens_ in scan_placeholders(commands).items():
        reasons.append(f"`{commands[i]}` has placeholder(s) {', '.join(tokens_)}")
    defined: set[str] = set()
    for command in commands:
        for tokens in _split_simple(command):
            args = _docker_args(tokens)
            if args:
                sub, rest = args[0], args[1:]
                if sub in ("container", "image", "network", "volume") and rest:
                    group, sub, rest = sub, rest[0], rest[1:]
                else:
                    group = ""
                pos = _positionals(rest, _RUN_VALUE_OPTS, _SHORT_VALUE_LETTERS)
                if sub in ("run", "create"):
                    image = run_image(rest)
                    if image and not is_local_image(image, defined) and not _official(image):
                        reasons.append(f"`{command}` runs image {image} that no earlier command built")
                elif sub == "build":
                    if _dockerfile_for(rest) not in starters:
                        reasons.append(f"`{command}` needs a Dockerfile in the workspace")
                elif sub == "compose":
                    if not any(f in starters for f in _COMPOSE_FILES):
                        reasons.append(f"`{command}` needs a compose file in the workspace")
                elif group in ("network", "volume") and sub in ("rm", "inspect") and pos:
                    if not set(pos) <= defined:
                        reasons.append(f"`{command}` refers to a {group} no earlier command created")
                elif (sub in _DOCKER_REFS or sub in _IMAGE_REFS or (group == "image" and sub in ("rm", "inspect"))) and pos:
                    targets = pos[:1] if sub in ("exec", "cp", "commit", "tag", "push", "save") else pos
                    missing = [t for t in targets if not is_local_image(t, defined)]
                    if missing:
                        reasons.append(f"`{command}` refers to {', '.join(missing)} that no earlier command created")
            elif tokens and tokens[0] not in _CREATING_TOOLS:
                created = defined | defined_names([command])
                for prev, arg in zip(tokens, tokens[1:]):
                    if prev in (">", ">>") or not _FILE_ARG.match(arg):
                        continue
                    if _norm(arg) in starters or arg.rsplit("/", 1)[-1] in starter_names:
                        continue
                    if arg not in created and _norm(arg) not in created:
                        reasons.append(f"`{command}` uses {arg}, which is not in the workspace")
                        break
        defined |= defined_names([command])
    return list(dict.fromkeys(reasons))


def _official(image: str) -> bool:
    base = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
    base = base.removeprefix("docker.io/").removeprefix("library/")
    return base in _OFFICIAL


# ================================================================ built-in tool shims

# Learner images whose userland is busybox (has `wget`, no `curl`).
BUSYBOX_IMAGES = frozenset({"docker:27-cli", "alpine:3.20", "alpine/git:2.45.2"})
SHIM_DIR = ".local/bin"  # /workspace/.local/bin, first on the learner PATH
CURL_SHIM_PATH = f"{SHIM_DIR}/curl"
CURL_SHIM = r"""#!/bin/sh
# demo shim: curl via busybox wget (this sandbox image has no curl).
# Supports `curl URL`, `curl -s URL`, `curl -fsS URL`, `curl -i URL` (headers),
# `curl -I URL` (headers only) and `curl -o FILE URL`. Other flags are ignored;
# the last non-flag argument is the URL.
include=0 head=0 out=- url=
while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) shift; out="$1" ;;
    -i|--include) include=1 ;;
    -I|--head) head=1 ;;
    --*) ;;
    -*)
      case "$1" in *I*) head=1 ;; esac
      case "$1" in *i*) include=1 ;; esac
      ;;
    *) url="$1" ;;
  esac
  shift
done
if [ -z "$url" ]; then
  echo "curl: no URL specified" >&2
  exit 2
fi
if [ "$head" = 1 ]; then
  exec wget -S --spider -q "$url" 2>&1
fi
if [ "$include" = 1 ]; then
  exec wget -S -qO- "$url" 2>&1
fi
exec wget -qO "$out" "$url"
"""
# The real curl wins when the image has one: then the shim is removed again.
CURL_SHIM_SETUP = (
    "if (PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin; command -v curl) >/dev/null 2>&1; "
    f"then rm -f /workspace/{CURL_SHIM_PATH}; else chmod +x /workspace/{CURL_SHIM_PATH}; fi"
)
CURL_SHIM_WARNING = (
    "on-camera `curl` runs a demo shim (/workspace/.local/bin/curl over busybox `wget -qO-`); "
    "the image has no curl"
)


def uses_tool(commands: Sequence[str], tool: str) -> bool:
    """Whether any simple command of these lines starts with ``tool``."""
    return any(tokens[0] == tool for command in commands for tokens in _split_simple(command))


def builtin_shims(commands: Sequence[str], image: str) -> tuple[dict[str, str], list[str], list[str]]:
    """Deterministic shims for CLI tools the on-camera commands need but the image lacks.

    Returns ``(starter files, setup commands, warnings)``; all empty when none apply.
    Currently: ``curl`` on busybox images (``docker:27-cli``, ``alpine``), as a
    wrapper over busybox ``wget`` in ``/workspace/.local/bin``.
    """
    if image in BUSYBOX_IMAGES and uses_tool(commands, "curl"):
        return {CURL_SHIM_PATH: CURL_SHIM}, [CURL_SHIM_SETUP], [CURL_SHIM_WARNING]
    return {}, [], []


def with_builtin_shims(
    plan: DemoSetupPlan | None, commands: Sequence[str], image: str, warnings: list[str]
) -> DemoSetupPlan | None:
    """``plan`` plus the built-in shims (setup commands first; idempotent)."""
    files, setup, notes = builtin_shims(commands, image)
    if not files and not setup:
        return plan
    for note in notes:
        if note not in warnings:
            warnings.append(note)
    base = plan or DemoSetupPlan()
    return base.model_copy(
        update={
            "starter_files": {**base.starter_files, **files},
            "setup_commands": [*setup, *(c for c in base.setup_commands if c not in setup)],
        }
    )


# ================================================================ validation

_FORBIDDEN: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bdocker\s+login\b"), "docker login"),
    (re.compile(r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b"), "pipes a download into a shell"),
    (
        re.compile(r"(?:^|\s)(?:-v|--volume)(?:\s+|=)[\"']?(?:/|~|\.|\$HOME|\$PWD|\$\{PWD\}|\$\(pwd\)|[A-Za-z]:\\)"),
        "bind-mounts a host path",
    ),
    (re.compile(r"--mount(?:\s+|=)\S*type=bind"), "bind-mounts a host path"),
    (re.compile(r"--privileged\b"), "runs a privileged container"),
    (re.compile(r"--(?:pid|ipc|uts|userns)(?:\s+|=)host\b"), "shares a host namespace"),
    (re.compile(r"--net(?:work)?(?:\s+|=)host\b"), "uses the host network"),
    (re.compile(r"(?:^|[\s;&|])sudo\s"), "uses sudo"),
)
_PUSH = re.compile(r"\bdocker\s+(?:image\s+)?push\s+(?:-\S+\s+)*(\S+)")


def command_problems(command: str) -> list[str]:
    problems = [why for pattern, why in _FORBIDDEN if pattern.search(command)]
    for target in _PUSH.findall(command):
        if not target.startswith(_LOCAL_REGISTRIES):
            problems.append(f"pushes {target} to an external registry")
    problems += [p for p in lint_script("#!/bin/sh\n" + command, allow_egress=True, require_json=False)]
    return list(dict.fromkeys(problems))


def _images_in(commands: Sequence[str], files: Mapping[str, str]) -> list[str]:
    """Remote images named by setup commands and generated Dockerfiles / compose files."""
    images: list[str] = []
    local: set[str] = set()
    for command in commands:
        for tokens in _split_simple(command):
            args = _docker_args(tokens)
            if not args:
                continue
            sub, rest = args[0], args[1:]
            if sub in ("container", "image") and rest:
                sub, rest = rest[0], rest[1:]
            if sub == "pull":
                images += _positionals(rest, frozenset({"--platform"}))[:1]
            elif sub in ("run", "create"):
                image = run_image(rest)
                if image:
                    images.append(image)
            elif sub == "build":
                local.update(_option_values(rest, ("-t", "--tag")))
    for path, content in files.items():
        name = path.rsplit("/", 1)[-1]
        if name == "Dockerfile" or name.endswith(".Dockerfile"):
            found, stages = _from_images(content)
            images += [i for i in found if i not in stages]
        elif name in _COMPOSE_FILES:
            images += _COMPOSE_IMAGE.findall(content)
    return [i for i in dict.fromkeys(images) if not is_local_image(i, local)]


def validate_plan(
    draft: DemoSetupDraft, commands: Sequence[str], warnings: list[str]
) -> DemoSetupPlan:
    """Checked plan from the model's draft. Raises :class:`SetupRejected` with every problem.

    Commands must not ``docker login``, push to external registries, bind-mount
    host paths, run privileged / host-namespace containers, pipe downloads into
    a shell or be destructive. Files must be workspace-relative. Images named by
    setup must be pinned (``name:tag``, not ``latest``). Substitutions must map
    a placeholder detected in the on-camera commands to a plain name.
    """
    problems: list[str] = []
    setup = [c.strip() for c in draft.setup_commands if c and c.strip()]
    teardown = [c.strip() for c in draft.teardown_commands if c and c.strip()]
    if len(setup) > MAX_SETUP_COMMANDS or len(teardown) > MAX_SETUP_COMMANDS:
        problems.append(f"more than {MAX_SETUP_COMMANDS} setup / teardown commands")
    for kind, listed in (("setup", setup), ("teardown", teardown)):
        for c in listed:
            if len(c) > MAX_SETUP_COMMAND_CHARS:
                problems.append(f"{kind} command longer than {MAX_SETUP_COMMAND_CHARS} characters")
            for why in command_problems(c):
                problems.append(f"{kind} `{c[:60]}`: {why}")

    files: dict[str, str] = {}
    if len(draft.starter_files) > MAX_SETUP_FILES:
        problems.append(f"more than {MAX_SETUP_FILES} starter files")
    for raw_path, content in draft.starter_files.items():
        try:
            path = safe_relative_path(raw_path)
        except ValueError as exc:
            problems.append(f"starter file {raw_path!r}: {exc}")
            continue
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            problems.append(f"starter file {path} is larger than {MAX_FILE_BYTES} bytes")
            continue
        files[path] = content.replace("\r\n", "\n")

    for image in _images_in(setup, files):
        if not is_pinned(image):
            problems.append(f"image {image} is not pinned to a tag (use e.g. {RECOMMENDED_IMAGES[0]})")

    wanted = set(all_placeholders(commands))
    subs: dict[str, str] = {}
    for key, value in draft.substitutions.items():
        key, value = str(key).strip(), str(value).strip()
        if key not in wanted:
            warnings.append(f"setup substitution {key!r} ignored (not a placeholder in the demo commands)")
            continue
        if not _VALUE.match(value) or find_placeholders(value):
            problems.append(f"substitution {key!r} -> {value!r} is not a concrete name")
            continue
        subs[key] = value

    if problems:
        raise SetupRejected("; ".join(dict.fromkeys(problems)))
    return DemoSetupPlan(
        setup_commands=setup,
        teardown_commands=teardown,
        starter_files=files,
        substitutions=subs,
        notes=draft.notes.strip()[:500],
    )


__all__ = [
    "BUSYBOX_IMAGES",
    "CURL_SHIM",
    "CURL_SHIM_PATH",
    "CURL_SHIM_SETUP",
    "NETWORK_HINT",
    "builtin_shims",
    "uses_tool",
    "with_builtin_shims",
    "RECOMMENDED_IMAGES",
    "DemoSetupDraft",
    "DemoSetupPlan",
    "SetupRejected",
    "all_placeholders",
    "apply_substitutions",
    "command_problems",
    "defined_names",
    "egress_reasons",
    "find_placeholders",
    "is_local_image",
    "is_pinned",
    "run_image",
    "scan_placeholders",
    "setup_reasons",
    "validate_plan",
]
