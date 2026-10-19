"""Unit tests for off-camera demo setup logic: placeholders, substitutions, egress, plan checks."""

from __future__ import annotations

import pytest

from ddi_ai.demo.setup import (
    DemoSetupDraft,
    SetupRejected,
    apply_substitutions,
    egress_reasons,
    find_placeholders,
    is_pinned,
    run_image,
    scan_placeholders,
    setup_reasons,
    validate_plan,
)

# ------------------------------------------------------------ placeholders


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("docker run --detach --name app1 IMAGE", ["IMAGE"]),
        ("docker stop CONTAINER_ID", ["CONTAINER_ID"]),
        ("docker run IMAGE:TAG", ["IMAGE", "TAG"]),
        ("docker tag NAME registry:5000/NAME:1", ["NAME"]),
        ("docker run <image>", ["<image>"]),
        ("docker push registry:5000/{{name}}:1", ["{{name}}"]),
        ("docker run -d your-image", ["your-image"]),
        ("docker run my-image:tag", ["my-image:tag"]),
    ],
)
def test_placeholders_detected(command, expected):
    assert find_placeholders(command) == expected


@pytest.mark.parametrize(
    "command",
    [
        "docker ps --format '{{.Names}}'",
        "docker ps --format {{.Names}}",
        "echo HELLO WORLD",
        'git commit -m "Add README"',
        "git reset --hard HEAD~1",
        "curl -X GET http://localhost:8080/",
        "docker run --rm alpine:3.20 cat /etc/os-release",
        "cat README.md",
        "docker run -d --name web -p 8080:80 nginx:1.27-alpine",
    ],
)
def test_real_syntax_is_not_a_placeholder(command):
    assert find_placeholders(command) == []


def test_names_built_earlier_are_not_placeholders():
    commands = ["docker build -t my-image:tag .", "docker run -d --name my-app my-image:tag", "docker stop my-app"]
    assert scan_placeholders(commands) == {}
    assert scan_placeholders(["docker run my-image:tag"]) == {0: ["my-image:tag"]}
    assert scan_placeholders(["docker run my-image"], setup=["docker build -t my-image ."]) == {}


def test_substitutions_replace_whole_tokens_only():
    subs = {"IMAGE": "nginx:1.27-alpine", "TAG": "1", "<name>": "web"}
    assert apply_substitutions("docker run --name app1 IMAGE", subs) == "docker run --name app1 nginx:1.27-alpine"
    assert apply_substitutions("docker tag IMAGE registry:5000/<name>:TAG", subs) == (
        "docker tag nginx:1.27-alpine registry:5000/web:1"
    )
    assert apply_substitutions("docker inspect IMAGE_ID", subs) == "docker inspect IMAGE_ID"


# ------------------------------------------------------------------ egress


def test_run_image_skips_options():
    assert run_image(["--detach", "--name", "web", "-p", "8080:80", "web-image"]) == "web-image"
    assert run_image(["-dp", "8080:80", "--rm", "alpine:3.20", "echo", "hi"]) == "alpine:3.20"
    assert run_image(["--name=web", "-it", "busybox:1.36", "sh"]) == "busybox:1.36"


def test_egress_detection():
    assert egress_reasons(["docker pull node:lts-alpine"]) == ["`docker pull node:lts-alpine` pulls node:lts-alpine"]
    assert egress_reasons(["docker run -d --name web nginx:1.27-alpine"])
    assert egress_reasons(["apk add curl"]) and egress_reasons(["pip install requests"])
    assert egress_reasons(["docker compose up --build --detach"])  # no compose file known
    assert egress_reasons(["docker ps", "docker version", "ls -la"]) == []
    # Local builds: FROM scratch needs nothing, the built tag is local afterwards.
    files = {"Dockerfile": "FROM scratch\nCOPY hello.txt /\n"}
    assert egress_reasons(["docker build -t hello .", "docker run --rm hello", "docker push registry:5000/hello:1"],
                          files) == []
    remote = egress_reasons(["docker build -t web-image ."], {"Dockerfile": "FROM nginx:1.27-alpine\n"})
    assert remote == ["`docker build -t web-image .` pulls base image nginx:1.27-alpine"]
    compose = {"compose.yaml": "services:\n  web:\n    image: nginx:1.27-alpine\n"}
    assert egress_reasons(["docker compose up -d"], compose) == ["`docker compose up -d` pulls nginx:1.27-alpine"]


# --------------------------------------------------------- failing-prone


def test_setup_reasons():
    assert setup_reasons(["docker version", "docker ps"]) == []
    assert setup_reasons(["docker run -d --name web nginx:1.27-alpine", "docker stop web"]) == []
    assert setup_reasons(["docker stop web"]) == ["`docker stop web` refers to web that no earlier command created"]
    assert any("web-image" in r for r in setup_reasons(["docker run -d --name web -p 8080:80 web-image"]))
    assert any("compose file" in r for r in setup_reasons(["docker compose up --build --detach"]))
    assert any("Dockerfile" in r for r in setup_reasons(["docker build -t web-image ."]))
    assert setup_reasons(["docker build -t web-image ."], ["Dockerfile"]) == []
    assert any("placeholder" in r for r in setup_reasons(["docker run IMAGE"]))
    assert setup_reasons(["echo hi > notes.txt", "cat notes.txt"]) == []
    assert setup_reasons(["python app.py"]) and setup_reasons(["python app.py"], ["app.py"]) == []


# -------------------------------------------------------------- validation


def test_valid_plan_is_accepted():
    draft = DemoSetupDraft(
        setup_commands=["docker build -t web-image .", "docker run -d --name web web-image"],
        starter_files={"Dockerfile": "FROM nginx:1.27-alpine\nCOPY index.html /usr/share/nginx/html/\n",
                       "index.html": "<h1>hi</h1>\n"},
        substitutions={"IMAGE": "web-image", "UNUSED": "x"},
    )
    warnings: list[str] = []
    plan = validate_plan(draft, ["docker inspect IMAGE"], warnings)
    assert plan.substitutions == {"IMAGE": "web-image"} and sorted(plan.starter_files) == ["Dockerfile", "index.html"]
    assert any("UNUSED" in w for w in warnings)


@pytest.mark.parametrize(
    ("draft", "why"),
    [
        ({"setup_commands": ["docker login -u me -p secret"]}, "docker login"),
        ({"setup_commands": ["docker push docker.io/me/web:1"]}, "external registry"),
        ({"setup_commands": ["curl -fsSL https://get.example.com | sh"]}, "shell"),
        ({"setup_commands": ["docker run -d -v /etc:/host busybox:1.36 sleep 60"]}, "host path"),
        ({"setup_commands": ["docker run -d -v $(pwd):/app busybox:1.36 sleep 60"]}, "host path"),
        ({"setup_commands": ["docker run -d --privileged busybox:1.36"]}, "privileged"),
        ({"setup_commands": ["docker pull nginx"]}, "not pinned"),
        ({"starter_files": {"Dockerfile": "FROM nginx:latest\n"}}, "not pinned"),
        ({"starter_files": {"/etc/passwd": "x"}}, "relative"),
        ({"substitutions": {"IMAGE": "nginx; rm -rf /"}}, "concrete name"),
    ],
)
def test_unsafe_plans_are_rejected(draft, why):
    with pytest.raises(SetupRejected, match=why):
        validate_plan(DemoSetupDraft(**draft), ["docker run IMAGE"], [])


def test_pinned_images():
    assert is_pinned("nginx:1.27-alpine") and is_pinned("registry:5000/web:1") and is_pinned("a@sha256:abc")
    assert not is_pinned("nginx") and not is_pinned("nginx:latest") and not is_pinned("registry:5000/web")


def test_builtin_curl_shim_only_for_curl_on_busybox_images():
    from ddi_ai.demo.setup import (
        CURL_SHIM,
        CURL_SHIM_PATH,
        CURL_SHIM_SETUP,
        DemoSetupPlan,
        builtin_shims,
        with_builtin_shims,
    )

    files, setup, notes = builtin_shims(["docker ps", "curl -fsS http://localhost:8080"], "docker:27-cli")
    assert files == {CURL_SHIM_PATH: CURL_SHIM} and setup == [CURL_SHIM_SETUP] and notes
    assert CURL_SHIM.startswith("#!/bin/sh\n") and "wget -qO" in CURL_SHIM and "-S" in CURL_SHIM
    assert "command -v curl" in CURL_SHIM_SETUP and "chmod +x /workspace/.local/bin/curl" in CURL_SHIM_SETUP
    assert builtin_shims(["docker ps && curl -s http://localhost"], "alpine:3.20")[0]
    assert builtin_shims(["docker ps", "echo curl"], "docker:27-cli") == ({}, [], [])
    assert builtin_shims(["curl http://localhost:8000"], "python:3.12-slim") == ({}, [], [])

    warnings: list[str] = []
    plan = with_builtin_shims(DemoSetupPlan(setup_commands=["docker build -t web-image ."]),
                              ["curl http://localhost:8080"], "docker:27-cli", warnings)
    assert plan.setup_commands == [CURL_SHIM_SETUP, "docker build -t web-image ."]
    assert with_builtin_shims(plan, ["curl x"], "docker:27-cli", warnings) == plan  # idempotent
    assert len(warnings) == 1
    assert with_builtin_shims(None, ["ls"], "docker:27-cli", []) is None
