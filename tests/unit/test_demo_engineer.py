"""Unit tests for the Demo Engineer (task 17.3; Req 5.4). Fake container backend, no Docker / browser."""

from __future__ import annotations

import copy
import json
import shlex

import pytest
from pydantic import ValidationError

from ddi_ai.agents.demo_engineer import (
    DemoEngineer,
    DemoEngineerError,
    ShotList,
    browser_demo_for,
    demo_commands,
    demo_urls,
    infer_demo_environment,
    minimal_spec,
)
from ddi_ai.agents.sandbox_builder import sandbox_spec_key
from ddi_ai.agents.scriptwriter import script_keys
from ddi_ai.config.loader import load_config
from ddi_ai.demo.executor import parse_cast
from ddi_ai.llm import LLMClient
from ddi_ai.sandbox.models import ExecResult
from ddi_ai.storage.files import LocalFileStorage
from tests.unit.test_sandbox_builder import KEYS_ENV, FakeLLM, _no_sleep
from tests.unit.test_sandbox_manager import FakeBackend, make_manager, template_spec

SLUG, LESSON = "docker", "s01e02"
PREFIX = f"courses/{SLUG}/demos/{LESSON}"


def section(sid, name, shot, start, end, narration="", samples=(), demo=None):
    attrs = {"section": name, "shot": shot}
    if demo:
        attrs["demo"] = demo
    return {
        "id": sid, "section": name, "shot": shot, "attrs": attrs, "start_seconds": start, "end_seconds": end,
        "narration": narration, "word_count": len(narration.split()), "samples": list(samples), "citations": [],
    }


def terminal(*commands):
    return {"kind": "terminal", "language": "bash", "code": "\n".join(f"$ {c}" for c in commands),
            "caption": None, "commands": list(commands)}


def script(commands=("echo hello", "ls"), narration="We run real commands.", **overrides):
    doc = {
        "course_slug": SLUG, "lesson_id": LESSON, "lesson_title": "Run a container", "lesson_type": "lesson",
        "technical": True, "physical_skill": False,
        "sections": [
            section("shot_01", "title_card", "slide", 0, 4, "Welcome."),
            section("shot_02", "concept", "slide", 4, 20, "Concepts."),
            section("shot_03", "demo", "screen_capture", 20, 50, narration,
                    [terminal(*commands)] if commands else [], demo="screen_capture"),
            section("shot_04", "summary", "slide", 50, 60, "Done."),
        ],
    }
    doc.update(overrides)
    return doc


@pytest.fixture
def storage(tmp_path):
    return LocalFileStorage(tmp_path)


def engineer(storage, backend=None, **config):
    backend = backend or FakeBackend()
    return DemoEngineer(storage, make_manager(backend, **config)), backend


# --------------------------------------------------------------- scope


@pytest.mark.parametrize(
    "change",
    [
        {"physical_skill": True},
        {"technical": False},
        "worked_example",
        "no_demo",
    ],
)
async def test_returns_none_without_a_screen_capture_demo(storage, change):
    doc = script()
    if change == "worked_example":
        demo = doc["sections"][2]
        demo["shot"], demo["attrs"] = "slide", {"section": "demo", "shot": "slide", "demo": "worked_example"}
    elif change == "no_demo":
        del doc["sections"][2]
    else:
        doc.update(change)
    eng, backend = engineer(storage)
    assert await eng.build(SLUG, LESSON, doc) is None
    assert backend.pulled == [] and backend.containers == {}  # no sandbox started
    assert storage.list(PREFIX) == []


# ------------------------------------------------------------- capture


async def test_records_terminal_demo_and_shotlist(storage):
    storage.save(script_keys(SLUG, LESSON)[1], json.dumps(script()).encode())
    eng, backend = engineer(storage)
    backend.exec_reply = lambda cmd: ExecResult("hello\n" if "echo hello" in cmd[-1] else "README.md\n", "", 0, 0.2)

    result = await eng.build(SLUG, LESSON)  # script read from storage

    sl = result.shotlist
    assert not sl.review_required and sl.review_reasons == []
    assert sl.sandbox_spec == "minimal" and sl.environment == "linux-shell"
    assert sl.section_id == "shot_03" and (sl.section_start_seconds, sl.section_end_seconds) == (20, 50)
    assert [s.label for s in sl.shots] == ["echo hello", "ls"]
    assert all(s.section_id == "shot_03" and s.source == "terminal.cast" and not s.failed for s in sl.shots)
    starts = [s.media_start_seconds for s in sl.shots]
    assert starts == sorted(starts)
    assert all(a.media_end_seconds <= b.media_start_seconds for a, b in zip(sl.shots, sl.shots[1:]))

    assert set(storage.list(PREFIX)) == {f"{PREFIX}/terminal.cast", f"{PREFIX}/shotlist.json"}
    header, events = parse_cast(storage.read_bytes(f"{PREFIX}/terminal.cast").decode())
    assert header["title"] == "Run a container" and "hello" in "".join(e[2] for e in events)
    assert sl.shots[-1].media_end_seconds <= events[-1][0] + 1e-6
    assert ShotList.from_json(storage.read_bytes(f"{PREFIX}/shotlist.json")) == sl
    # Sandbox torn down in finally.
    assert backend.containers == {} and backend.networks == {} and backend.volumes == {}


async def test_uses_saved_sandbox_spec(storage):
    storage.save(sandbox_spec_key(SLUG, LESSON), template_spec("python").to_json().encode())
    eng, backend = engineer(storage)
    result = await eng.build(SLUG, LESSON, script(commands=("python --version",)))
    assert result.shotlist.sandbox_spec == "saved" and result.shotlist.environment == "python"
    assert backend.pulled == ["python:3.12-slim"]


async def test_failed_command_is_recorded_and_flagged(storage):
    eng, backend = engineer(storage)
    backend.exec_reply = lambda cmd: ExecResult("", "sh: nope: not found\n", 127, 0.01)
    result = await eng.build(SLUG, LESSON, script(commands=("nope", "echo after")))
    sl = result.shotlist
    assert sl.review_required and any("exit code 127" in r for r in sl.review_reasons)
    first, second = sl.shots
    assert first.failed and first.exit_code == 127 and first.status == "failed"
    assert second.failed and second.status == "skipped" and second.exit_code is None
    assert len(backend.execs) == 1
    assert "not found" in storage.read_bytes(f"{PREFIX}/terminal.cast").decode()
    assert backend.containers == {}


async def test_sandbox_refused_is_reported_not_faked(storage):
    eng, backend = engineer(storage)  # allow_dind is false by default
    result = await eng.build(SLUG, LESSON, script(commands=("docker run hello-world",)))
    sl = result.shotlist
    assert sl.environment == "docker" and sl.terminal is None and sl.shots == []
    assert sl.review_required and "Docker-in-Docker" in sl.review_reasons[0]
    assert storage.list(PREFIX) == [f"{PREFIX}/shotlist.json"]
    assert backend.containers == {}


async def test_screen_capture_without_anything_recordable_is_flagged(storage):
    eng, _ = engineer(storage)
    result = await eng.build(SLUG, LESSON, script(commands=()))
    assert result.shotlist.shots == [] and result.shotlist.review_required
    assert "nothing recorded" in result.shotlist.review_reasons[0]


async def test_stale_demo_files_are_removed(storage):
    storage.save(f"{PREFIX}/browser.webm", b"old")
    storage.save(f"{PREFIX}/screenshots/01-goto.png", b"old")
    eng, _ = engineer(storage)
    await eng.build(SLUG, LESSON, script())
    assert not storage.exists(f"{PREFIX}/browser.webm")
    assert not storage.exists(f"{PREFIX}/screenshots/01-goto.png")


async def test_missing_script_raises(storage):
    eng, _ = engineer(storage)
    with pytest.raises(DemoEngineerError, match="scriptwriter"):
        await eng.build(SLUG, LESSON)


# ----------------------------------------------------------- extraction


def test_commands_from_code_when_commands_list_missing():
    sample = {"kind": "terminal", "code": "# comment\n$ git init\n$ git status\n", "commands": []}
    assert demo_commands({"samples": [sample, {"kind": "code", "code": "print(1)"}]}) == ["git init", "git status"]


def test_environment_inference():
    assert infer_demo_environment(["ls", "git init"]) == "git"
    assert infer_demo_environment(["docker ps", "git log"]) == "docker"
    assert infer_demo_environment(["pip install x", "python app.py"]) == "python"
    assert infer_demo_environment(["cat a.txt"]) == "linux-shell"
    assert minimal_spec(LESSON, "T", ["git init"]).image == "alpine/git:2.45.2"


def test_browser_steps_only_from_narration_urls():
    sec = section(
        "shot_03", "demo", "screen_capture", 0, 10,
        "Open https://hub.docker.com/_/nginx. Then curl the page. Internal: http://10.0.0.1/admin",
        demo="screen_capture",
    )
    commands = ["curl https://example.com/"]
    warnings: list[str] = []
    assert demo_urls(sec, commands) == ["https://hub.docker.com/_/nginx", "http://10.0.0.1/admin"]
    demo = browser_demo_for(sec, commands, warnings=warnings)
    assert [s.action for s in demo.steps] == ["goto", "scroll"]
    assert demo.steps[0].url == "https://hub.docker.com/_/nginx" and demo.steps[0].screenshot
    assert any("10.0.0.1" in w for w in warnings)
    assert browser_demo_for(section("x", "demo", "screen_capture", 0, 1, "no links"), [], warnings=[]) is None


def test_explicit_browser_steps_are_validated():
    sec = section("shot_03", "demo", "screen_capture", 0, 10, demo="screen_capture")
    sec["browser_steps"] = [{"action": "goto", "url": "https://example.com/"},
                            {"action": "fill", "selector": "#password", "value": "x"}]
    warnings: list[str] = []
    assert browser_demo_for(sec, [], warnings=warnings) is None and "credential" in warnings[0]


def test_shotlist_rejects_overlapping_shots():
    shot = {"id": "demo_01", "order": 1, "kind": "terminal", "source": "terminal.cast", "section_id": "shot_03",
            "label": "ls", "media_start_seconds": 1.0, "media_end_seconds": 3.0, "status": "ok", "failed": False}
    later = copy.deepcopy(shot) | {"id": "demo_02", "order": 2, "media_start_seconds": 2.0, "media_end_seconds": 4.0}
    base = {"course_slug": SLUG, "lesson_id": LESSON, "section_id": "shot_03",
            "section_start_seconds": 0, "section_end_seconds": 10}
    with pytest.raises(ValidationError, match="starts before"):
        ShotList(**base, shots=[shot, later])
    with pytest.raises(ValidationError, match="before media_start"):
        ShotList(**base, shots=[shot | {"media_end_seconds": 0.5}])


# ------------------------------------------------- off-camera setup (fake Docker daemon)


class FakeDocker:
    """Docker daemon state of the current sandbox; a fresh sandbox (dind probe) starts empty."""

    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.images: set[str] = set()
        self.containers: set[str] = set()
        self.log: list[str] = []  # every command that ran (setup and on camera), in order
        self.egress: list[bool] = []  # was the sandbox network non-internal when it ran
        self.sandboxes = 0
        backend.exec_reply = self

    def __call__(self, cmd):
        if cmd[0] == "docker":  # dind readiness probe of a new sandbox
            self.sandboxes += 1
            self.images, self.containers = set(), set()
            return ExecResult("27.3.1\n", "", 0, 0.1)
        script = cmd[-1]
        line = script.split("\n")[1] if script.startswith("cd ") else script  # recorded commands are wrapped
        self.log.append(line)
        egress = any(not n["internal"] for n in self.backend.networks.values())
        self.egress.append(egress)
        words = shlex.split(line)
        if words[:2] == ["docker", "pull"]:
            self.images.add(words[-1])
            return ExecResult(f"Status: Downloaded newer image for {words[-1]}\n", "", 0, 2.0)
        if words[:2] == ["docker", "run"]:
            image = words[-1]
            if image != image.lower():
                return ExecResult("", "docker: invalid reference format: repository name must be lowercase.\n", 125, 0.1)
            if image not in self.images and not egress:
                return ExecResult("", f"Unable to find image '{image}' locally\n", 125, 0.1)
            self.images.add(image)
            if "--name" in words:
                self.containers.add(words[words.index("--name") + 1])
            return ExecResult("3f2a1b9c\n", "", 0, 0.5)
        if words[:2] == ["docker", "stop"]:
            if words[2] in self.containers:
                return ExecResult(f"{words[2]}\n", "", 0, 0.3)
            return ExecResult("", f"Error response from daemon: No such container: {words[2]}\n", 1, 0.1)
        return ExecResult("", "", 0, 0.1)


def docker_engineer(storage, replies=None, *, network=True):
    backend = FakeBackend()
    world = FakeDocker(backend)
    fake = llm = None
    if replies is not None:
        fake = FakeLLM(*[json.dumps(r) for r in replies])
        llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    manager = make_manager(backend, allow_dind=True, network_enabled=network)
    return DemoEngineer(storage, manager, llm=llm), world, fake


def save_script(storage, doc, markdown=None):
    md_key, json_key = script_keys(SLUG, LESSON)
    storage.save(json_key, json.dumps(doc).encode())
    if markdown is not None:
        storage.save(md_key, markdown.encode())


def cast_text(storage):
    return "".join(e[2] for e in parse_cast(storage.read_bytes(f"{PREFIX}/terminal.cast").decode())[1])


START_WEB = {"setup_commands": ["docker run -d --name web nginx:1.27-alpine"], "notes": "web must be running"}


async def test_setup_runs_off_camera_before_recording_and_is_cached(storage):
    save_script(storage, script(commands=("docker stop web",)))
    eng, world, fake = docker_engineer(storage, [START_WEB])

    result = await eng.build(SLUG, LESSON)

    sl = result.shotlist
    assert not sl.review_required, sl.review_reasons
    assert world.log == ["docker run -d --name web nginx:1.27-alpine", "docker stop web"]  # setup first
    assert all(world.egress)  # the setup pulls nginx, so the sandbox got egress
    assert sl.setup_source == "llm" and sl.setup_commands == START_WEB["setup_commands"]
    assert [s.label for s in sl.shots] == ["docker stop web"]
    assert len(sl.attempts) == 1 and sl.attempts[0].ok and sl.attempts[0].setup[0].exit_code == 0
    cast = cast_text(storage)
    assert "docker stop web" in cast and "nginx" not in cast and "3f2a1b9c" not in cast  # setup not on camera
    assert len(fake.calls) == 1 and "docker stop web" in json.dumps(fake.calls[0], default=str)
    assert storage.exists(f"{PREFIX}/setup.json")

    # Resume: the clean recording is reused (no sandbox, no LLM).
    again = await eng.build(SLUG, LESSON)
    assert again.reused and world.sandboxes == 1 and len(fake.calls) == 1
    # Forced re-recording uses the cached plan, not the LLM.
    forced = await eng.build(SLUG, LESSON, force=True)
    assert forced.shotlist.setup_source == "cache" and not forced.review_required
    assert world.sandboxes == 2 and len(fake.calls) == 1


async def test_placeholder_substituted_in_recording_and_script(storage):
    command = "docker run --detach --name app1 IMAGE"
    save_script(storage, script(commands=(command,)), markdown=f"## Demo\n\n```bash\n$ {command}\n```\n")
    plan = {"setup_commands": ["docker pull nginx:1.27-alpine"], "substitutions": {"IMAGE": "nginx:1.27-alpine"}}
    eng, world, fake = docker_engineer(storage, [plan])

    result = await eng.build(SLUG, LESSON)

    sl = result.shotlist
    concrete = "docker run --detach --name app1 nginx:1.27-alpine"
    assert not sl.review_required, sl.review_reasons
    assert "IMAGE" in json.dumps(fake.calls[0], default=str)  # the planner was told about the placeholder
    assert sl.substitutions == {"IMAGE": "nginx:1.27-alpine"} and sl.script_updated
    assert sl.script_commands == [command] and sl.recorded_commands == [concrete]
    assert [s.label for s in sl.shots] == [concrete] and world.log[-1] == concrete
    md_key, json_key = script_keys(SLUG, LESSON)
    sample = json.loads(storage.read_bytes(json_key))["sections"][2]["samples"][0]
    assert sample["commands"] == [concrete] and sample["code"] == f"$ {concrete}"
    assert concrete in storage.read_bytes(md_key).decode() and "IMAGE" not in storage.read_bytes(md_key).decode()
    # The updated script matches the recording, so a resume keeps it.
    assert (await eng.build(SLUG, LESSON)).reused


async def test_placeholder_without_setup_is_flagged_not_run(storage):
    eng, world, _ = docker_engineer(storage)  # no LLM
    result = await eng.build(SLUG, LESSON, script(commands=("docker run --detach --name app1 IMAGE",)))
    sl = result.shotlist
    assert sl.review_required and any("unresolved placeholder(s) IMAGE" in r for r in sl.review_reasons)
    assert world.sandboxes == 0 and sl.terminal is None


async def test_egress_needed_but_disabled_is_flagged_explicitly(storage):
    eng, world, fake = docker_engineer(storage, [], network=False)
    result = await eng.build(SLUG, LESSON, script(commands=("docker pull node:lts-alpine",)))
    sl = result.shotlist
    assert sl.review_required and sl.terminal is None
    assert "needs outbound network: set DDI__SANDBOX__NETWORK_ENABLED=true" in sl.review_reasons[0]
    assert sl.needs_network == ["`docker pull node:lts-alpine` pulls node:lts-alpine"]
    assert world.sandboxes == 0 and fake.calls == []  # nothing started, no LLM spent


async def test_failed_demo_is_retried_once_with_the_error(storage):
    save_script(storage, script(commands=("docker stop web",)))
    eng, world, fake = docker_engineer(storage, [{"setup_commands": [], "notes": "nothing needed"}, START_WEB])

    result = await eng.build(SLUG, LESSON)

    sl = result.shotlist
    assert not sl.review_required, sl.review_reasons
    assert len(fake.calls) == 2 and "No such container: web" in json.dumps(fake.calls[1], default=str)
    first, second = sl.attempts
    assert first.recorded and not first.ok and "No such container" in first.failure
    assert second.ok and second.setup_source == "llm_retry" and sl.setup_source == "llm_retry"
    assert world.sandboxes == 2  # a fresh sandbox for the retry
    assert "No such container" not in cast_text(storage)  # the stored cast is the successful attempt
    cached = json.loads(storage.read_bytes(f"{PREFIX}/setup.json"))
    assert cached["source"] == "llm_retry" and cached["plan"]["setup_commands"] == START_WEB["setup_commands"]


async def test_flagged_demo_is_recorded_again_on_resume_and_clears_review(storage):
    from ddi_ai.agents.qa_critic import collect_review_items

    save_script(storage, script(commands=("docker stop web",)))
    first, _, _ = docker_engineer(storage)  # no LLM: the real failure is recorded and flagged
    flagged = await first.build(SLUG, LESSON)
    assert flagged.review_required and "demo:s01e02" in [i.item for i in collect_review_items(storage, SLUG)[0]]

    resumed, world, fake = docker_engineer(storage, [START_WEB])
    result = await resumed.build(SLUG, LESSON)
    assert not result.reused and not result.review_required and world.sandboxes == 1 and len(fake.calls) == 1
    assert "demo:s01e02" not in [i.item for i in collect_review_items(storage, SLUG)[0]]


# ------------------------------------------------- built-in tool shims / setup cache


async def test_curl_shim_is_injected_for_curl_on_docker_cli(storage):
    from ddi_ai.demo.setup import CURL_SHIM_PATH, CURL_SHIM_SETUP
    from tests.unit.test_sandbox_manager import tar_members

    eng, world, _ = docker_engineer(storage)  # no LLM: the shim does not depend on it
    result = await eng.build(SLUG, LESSON, script(commands=("docker ps", "curl http://localhost:8080")))

    sl = result.shotlist
    assert sl.environment == "docker" and not sl.review_required, sl.review_reasons
    assert world.log[0] == CURL_SHIM_SETUP  # off camera, before the recording
    assert sl.setup_files == [CURL_SHIM_PATH] and sl.setup_commands == [CURL_SHIM_SETUP]
    assert any("curl" in w and "shim" in w for w in sl.warnings)
    assert "wget" not in cast_text(storage)  # the shim itself is not on camera
    members = tar_members(world.backend.archives[0][2])
    shim = members[CURL_SHIM_PATH]
    assert shim.mode == 0o755 and (shim.uid, shim.gid) == (1000, 1000)
    assert members[".local/bin"].isdir()


async def test_no_curl_shim_without_curl_or_on_other_images(storage):
    eng, world, _ = docker_engineer(storage)
    sl = (await eng.build(SLUG, LESSON, script(commands=("docker ps",)))).shotlist
    assert sl.setup_files == [] and sl.setup_commands == []

    storage.save(sandbox_spec_key(SLUG, LESSON), template_spec("python").to_json().encode())
    eng2, backend = engineer(storage)
    sl2 = (await eng2.build(SLUG, LESSON, script(commands=("curl http://localhost:8000",)), force=True)).shotlist
    assert sl2.environment == "python" and sl2.setup_files == [] and sl2.setup_commands == []
    assert not any("shim" in w for w in sl2.warnings)


async def test_failed_cached_plan_is_not_reused(storage):
    save_script(storage, script(commands=("docker stop web",)))
    nothing = {"setup_commands": [], "notes": "nothing needed"}
    first, _, _ = docker_engineer(storage, [nothing, nothing])
    flagged = await first.build(SLUG, LESSON)
    assert flagged.review_required and len(flagged.shotlist.attempts) == 2
    assert json.loads(storage.read_bytes(f"{PREFIX}/setup.json"))["last_ok"] is False

    resumed, world, fake = docker_engineer(storage, [START_WEB])
    result = await resumed.build(SLUG, LESSON)
    assert len(fake.calls) == 1  # re-derived instead of reusing the failed plan
    assert not result.review_required and result.shotlist.setup_source == "llm"
    cached = json.loads(storage.read_bytes(f"{PREFIX}/setup.json"))
    assert cached["last_ok"] is True and cached["schema_version"] == 2


async def test_old_schema_setup_cache_is_ignored(storage):
    save_script(storage, script(commands=("docker stop web",)))
    eng, _, _ = docker_engineer(storage, [START_WEB])
    await eng.build(SLUG, LESSON)
    cached = json.loads(storage.read_bytes(f"{PREFIX}/setup.json"))
    cached["schema_version"], cached["last_ok"] = 1, None  # e.g. made before the shared dind netns
    storage.save(f"{PREFIX}/setup.json", json.dumps(cached).encode())

    no_llm, _, _ = docker_engineer(storage)
    result = await no_llm.build(SLUG, LESSON, force=True)
    assert result.shotlist.setup_source == "none" and result.review_required


# ------------------------------------------- narrate-over-demo: several screen_capture sections


def demo_heavy_script():
    doc = script()
    seg1 = section("shot_03", "demo", "screen_capture", 20, 35, "We type echo one.", [terminal("echo one")],
                   demo="screen_capture")
    seg2 = section("shot_04", "demo", "screen_capture", 35, 50, "Now two commands.", [terminal("echo two", "ls")],
                   demo="screen_capture")
    seg1["attrs"] |= {"demo_id": "demo_01", "concept": "Print text"}
    seg2["attrs"] |= {"demo_id": "demo_02", "concept": "List files"}
    doc["sections"] = [doc["sections"][0], doc["sections"][1], seg1, seg2,
                       section("shot_05", "summary", "slide", 50, 60, "Done.")]
    return doc


def _data(text):
    return [e[2] for e in parse_cast(text)[1]]


async def test_every_screen_capture_section_recorded_in_one_session(storage):
    storage.save(script_keys(SLUG, LESSON)[1], json.dumps(demo_heavy_script()).encode())
    eng, backend = engineer(storage)
    replies = {"echo one": "one\n", "echo two": "two\n", "ls": "README.md\n"}
    backend.exec_reply = lambda cmd: ExecResult(
        next((out for c, out in replies.items() if f"\n{c}\n" in cmd[-1]), ""), "", 0, 0.1
    )

    result = await eng.build(SLUG, LESSON)

    sl = result.shotlist
    assert not sl.review_required, sl.review_reasons
    assert len({e["id"] for e in backend.execs}) == 1  # one sandbox for the whole lesson
    assert backend.containers == {}  # torn down
    assert [s.label for s in sl.shots] == ["echo one", "echo two", "ls"]
    assert [s.section_id for s in sl.shots] == ["shot_03", "shot_04", "shot_04"]
    assert [s.source for s in sl.shots] == ["shot_03.cast", "shot_04.cast", "shot_04.cast"]
    assert [(r.section_id, r.demo_id, r.cast, r.commands) for r in sl.sections] == [
        ("shot_03", "demo_01", "shot_03.cast", ["echo one"]),
        ("shot_04", "demo_02", "shot_04.cast", ["echo two", "ls"]),
    ]
    assert sl.section_ids == ["shot_03", "shot_04"] and sl.terminal == "terminal.cast"
    assert set(storage.list(PREFIX)) == {
        f"{PREFIX}/{name}" for name in ("terminal.cast", "shot_03.cast", "shot_04.cast", "shotlist.json")
    }

    # The section casts hold exactly the session's events (real output), cut per section.
    whole = _data(storage.read_bytes(f"{PREFIX}/terminal.cast").decode())
    first = _data(storage.read_bytes(f"{PREFIX}/shot_03.cast").decode())
    second = _data(storage.read_bytes(f"{PREFIX}/shot_04.cast").decode())
    assert first[0] == second[0] == "$ "
    assert first + second[1:] == whole
    assert "one\r\n" in first and "two\r\n" in second and "README.md\r\n" in second and "two\r\n" not in first
    for shot in sl.shots:
        events = parse_cast(storage.read_bytes(f"{PREFIX}/{shot.source}").decode())[1]
        assert 0 <= shot.media_start_seconds < shot.media_end_seconds <= events[-1][0] + 1e-6

    # Resume: same commands and sections -> reused; a different section split -> recorded again.
    assert (await eng.build(SLUG, LESSON)).reused
    moved = demo_heavy_script()
    moved["sections"][3]["id"] = "shot_09"
    assert not (await eng.build(SLUG, LESSON, moved)).reused


async def test_failure_in_one_section_skips_the_rest_and_flags(storage):
    eng, backend = engineer(storage)
    backend.exec_reply = lambda cmd: (
        ExecResult("", "sh: echo: broken\n", 1, 0.1) if "\necho one\n" in cmd[-1] else ExecResult("ok\n", "", 0, 0.1)
    )
    sl = (await eng.build(SLUG, LESSON, demo_heavy_script())).shotlist
    assert sl.review_required
    assert [(s.label, s.status) for s in sl.shots] == [("echo one", "failed"), ("echo two", "skipped"), ("ls", "skipped")]
    assert _data(storage.read_bytes(f"{PREFIX}/shot_04.cast").decode()) == ["$ "]  # nothing faked


def test_screen_capture_section_merges_samples_for_qa():
    from ddi_ai.agents.demo_engineer import screen_capture_section, screen_capture_sections

    doc = demo_heavy_script()
    assert [s["id"] for s in screen_capture_sections(doc)] == ["shot_03", "shot_04"]
    merged = screen_capture_section(doc)
    assert merged["id"] == "shot_03" and demo_commands(merged) == ["echo one", "echo two", "ls"]
    assert screen_capture_sections(doc | {"technical": False}) == []
