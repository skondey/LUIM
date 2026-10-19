"""Unit tests for the Sandbox Builder sub-agent (task 16.3; Req 5.5, 16). Fake LLM, no network, no Docker."""

from __future__ import annotations

import json

import pytest

from ddi_ai.agents.sandbox_builder import (
    FALLBACK_NOTE,
    SandboxBuilder,
    infer_environment,
    sandbox_spec_key,
    script_samples,
)
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import SandboxSection
from ddi_ai.llm import LLMAccountError, LLMClient
from ddi_ai.models.course import Lesson, PracticePlan
from ddi_ai.models.practice import PRACTICE_MODALITIES
from ddi_ai.sandbox.models import ENVIRONMENTS, SandboxSpec
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
BUILDABLE = {"terminal_sandbox", "code_sandbox", "spreadsheet_task", "document_task"}

DOCKER_VALIDATOR = """#!/bin/sh
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
if docker image inspect registry:5000/web:1 >/dev/null 2>&1; then check built true "built"; else check built false "build it"; fi
if wget -qO- http://registry:5000/v2/web/tags/list 2>/dev/null | grep -q '"1"'; then check pushed true "pushed"; else check pushed false "push it"; fi
printf '{"passed":%s,"checks":[%s]}\\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
"""

SCRIPT_JSON = {
    "lesson_id": "s01e02",
    "sections": [
        {"section": "demo", "samples": [{"code": "docker build -t registry:5000/web:1 .", "language": "bash"}]},
        {"section": "exercise", "code_samples": [{"code": "FROM scratch\nCOPY index.html /", "language": "dockerfile"}]},
        {"section": "summary", "text": "no samples here"},
    ],
}


class FakeLLM:
    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_builder(*replies: str, storage=None, **sandbox) -> tuple[SandboxBuilder, FakeLLM]:
    fake = FakeLLM(*replies)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    config = SandboxSection(**sandbox) if sandbox else None
    return SandboxBuilder(llm, storage=storage, sandbox_config=config), fake


def lesson(modality: str = "terminal_sandbox", *, title: str = "Push your first Docker image", **practice) -> Lesson:
    plan = {"modality": modality, "task": "Build the web image and push it to the registry."}
    if modality in ("case_analysis", "document_task", "scenario_chat", "design_task"):
        plan["rubric"] = ["States the facts", "Applies the rule"]
    plan.update(practice)
    return Lesson(
        id="s01e02",
        title=title,
        type="hands-on" if modality not in ("quiz_only", "none") else "theory",
        practical=modality not in ("quiz_only", "none"),
        duration_minutes=10,
        summary="Build an image and push it to a registry.",
        practice=PracticePlan(**plan),
    )


def docker_draft(**overrides) -> str:
    data = {
        "title": "Push an image to the sandbox registry",
        "environment": "docker",
        "image": "docker:27-cli",
        "starter_files": [
            {"path": "README.md", "content": "# Push\nBuild and push registry:5000/web:1\n"},
            {"path": "Dockerfile", "content": "FROM scratch\nCOPY index.html /index.html\n"},
            {"path": "index.html", "content": "<h1>hi</h1>\n"},
        ],
        "tasks": [
            {"id": "build-push", "title": "Build and push", "instruction": "Build registry:5000/web:1 and push it.",
             "hints": ["docker build -t ...", "docker push registry:5000/web:1"], "validator_id": "web-pushed"},
        ],
        "validators": [{"id": "web-pushed", "content": DOCKER_VALIDATOR, "timeout_seconds": 20}],
        "reference_solution": "#!/bin/sh\nset -e\ncd /workspace\ndocker build -t registry:5000/web:1 .\ndocker push registry:5000/web:1\n",
        "resources": {"cpus": 2, "memory_mb": 99999},
        "ttl_minutes": 120,
        "requires_dind": True,
        "registry": True,
    }
    data.update(overrides)
    return json.dumps(data)


# ---------------------------------------------------------------- scope


@pytest.mark.parametrize("modality", sorted(set(PRACTICE_MODALITIES) - BUILDABLE))
async def test_non_sandbox_modalities_return_none(modality):
    builder, fake = make_builder()
    kwargs = {"auto_validatable": True, "validator_hint": "answer is 42"} if modality in ("simulation", "problem_set", "lab_simulation") else {}
    assert await builder.build(lesson(modality, **kwargs)) is None
    assert fake.calls == []


# ------------------------------------------------------------ LLM path


async def test_docker_basics_lesson_gets_tasks_validators_and_registry(tmp_path):
    storage = LocalFileStorage(tmp_path)
    builder, fake = make_builder(docker_draft(), storage=storage)
    result = await builder.build(lesson(), SCRIPT_JSON, course_title="Docker from Zero", subject="Docker", slug="docker")

    spec = result.spec
    assert result.source == "llm" and spec.environment == "docker" and spec.image == "docker:27-cli"
    assert spec.requires_dind and spec.registry and not spec.allow_egress
    assert [t.validator_id for t in spec.tasks] == ["web-pushed"] and spec.validators[0].filename == "web-pushed.sh"
    assert spec.validators[0].timeout_seconds == 20 and spec.reference_solution
    # Clamped to the test profile (ttl_seconds 300, memory 2048 MB, 1 CPU).
    assert spec.ttl_minutes == 5 and spec.resources.memory_mb == 2048 and spec.resources.cpus == 1.0
    assert any("allow_dind" in w for w in result.warnings)

    assert result.storage_key == sandbox_spec_key("docker", "s01e02") == "courses/docker/sandboxes/s01e02.json"
    assert SandboxSpec.from_json(storage.read_bytes(result.storage_key)) == spec
    assert result.tokens > 0

    prompt = fake.calls[0]["messages"][-1]["content"]
    assert "{{" not in prompt and "Suggested environment: docker" in prompt
    assert "docker build -t registry:5000/web:1 ." in prompt and "dockerfile" in prompt
    assert "docker:27-cli" in prompt


async def test_image_outside_allow_list_is_rejected():
    builder, _ = make_builder(docker_draft(image="someone/docker-with-miner:latest"))
    result = await builder.build(lesson())
    assert result.source == "fallback" and result.spec.image == "docker:27-cli"
    assert any("allow-list" in w for w in result.warnings)
    assert FALLBACK_NOTE in result.spec.notes


@pytest.mark.parametrize(
    ("validator", "reason"),
    [
        ("#!/bin/sh\nrm -rf /\necho '{\"passed\":true}'\n", "rm -rf /"),
        ("#!/bin/sh\ncurl -s https://hub.docker.com/v2/x\necho '{\"passed\":true}'\n", "external hosts"),
        ("echo '{\"passed\":true}'\n", "shebang"),
        ("#!/bin/bash\necho '{\"passed\":true}'\n", "bash"),  # docker:27-cli has no bash
    ],
)
async def test_unsafe_validators_fall_back(validator, reason):
    draft = docker_draft(validators=[{"id": "web-pushed", "content": validator}])
    builder, _ = make_builder(draft)
    result = await builder.build(lesson())
    assert result.source == "fallback"
    assert any(reason in w for w in result.warnings), result.warnings


async def test_destructive_reference_solution_falls_back():
    builder, _ = make_builder(docker_draft(reference_solution="#!/bin/sh\nrm -rf / --no-preserve-root\n"))
    result = await builder.build(lesson())
    assert result.source == "fallback" and any("reference solution" in w for w in result.warnings)


async def test_unparsable_llm_reply_falls_back():
    builder, fake = make_builder("not json", "still not json")
    result = await builder.build(lesson())
    assert len(fake.calls) == 2  # one repair attempt
    spec = result.spec
    assert result.source == "fallback" and spec.environment == "docker" and spec.registry and spec.requires_dind
    assert spec.validators[0].id == "docker-check" and spec.reference_solution
    assert any(f.path == "LESSON.md" and "Build the web image" in f.content for f in spec.starter_files)


async def test_account_error_propagates_instead_of_falling_back():
    # No credit / bad key is fatal for the run: no template fallback.
    async def broke(**_kwargs):
        raise LLMAccountError("credit balance is too low", kind="billing", provider="anthropic")

    llm = LLMClient(load_config("test", env=KEYS_ENV), broke, sleep=_no_sleep)
    with pytest.raises(LLMAccountError):
        await SandboxBuilder(llm).build(lesson())


async def test_egress_request_is_dropped_when_network_disabled():
    draft = json.dumps(
        {
            "environment": "python",
            "image": "python:3.12-slim",
            "starter_files": [{"path": "main.py", "content": "print('hi')\n"}],
            "tasks": [{"id": "t1", "instruction": "Run main.py", "validator_id": "ran"}],
            "validators": [{"id": "ran", "content": "#!/bin/sh\n[ -f main.py ] && echo '{\"passed\":true,\"checks\":[{\"name\":\"f\",\"passed\":true,\"message\":\"\"}]}'\n"}],
            "reference_solution": "#!/bin/sh\npython3 main.py\n",
            "allow_egress": True,
        }
    )
    builder, _ = make_builder(draft)
    result = await builder.build(lesson("code_sandbox", title="Python basics"))
    assert result.source == "llm" and result.spec.allow_egress is False and not result.spec.requires_dind
    assert any("outbound network" in w for w in result.warnings)


async def test_egress_kept_when_enabled():
    draft = json.loads(docker_draft())
    draft.update(environment="python", image="python:3.12-slim", requires_dind=False, registry=False, allow_egress=True)
    draft["validators"] = [{"id": "web-pushed", "content": "#!/bin/sh\ncurl -s https://pypi.org >/dev/null && echo '{\"passed\":true}'\n"}]
    draft["reference_solution"] = "#!/bin/sh\npip install requests\n"
    builder, _ = make_builder(json.dumps(draft), network_enabled=True)
    result = await builder.build(lesson("code_sandbox"))
    assert result.source == "llm" and result.spec.allow_egress


# ------------------------------------------------------------- fallback


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_fallback_spec_for_every_environment(env):
    builder, _ = make_builder()
    spec = builder.fallback_spec(lesson(), env)
    assert spec.environment == env and spec.source == "fallback" and spec.tasks and spec.validators
    assert spec.reference_solution and spec.ttl_minutes == 5  # test profile ttl_seconds: 300
    assert SandboxSpec.from_json(spec.to_json()) == spec


async def test_spreadsheet_task_uses_spreadsheet_template():
    builder, _ = make_builder("x", "y")
    result = await builder.build(
        lesson("spreadsheet_task", title="Monthly budget", auto_validatable=True, validator_hint="category totals match")
    )
    assert result.spec.environment == "spreadsheet"
    assert any(f.path == "expenses.csv" for f in result.spec.starter_files)


# --------------------------------------------------------------- helpers


def test_infer_environment():
    assert infer_environment(lesson()) == "docker"
    assert infer_environment(lesson(title="Push your first image")) == "linux-shell"  # no keyword: modality default
    assert infer_environment(lesson(title="Branches and commits with Git", task="Create a branch")) == "git"
    assert infer_environment(lesson(title="Filtering rows", task="Write a SELECT with WHERE in SQLite")) == "sql"
    plain = lesson("code_sandbox", title="Loops", task="Print the numbers 1 to 10")
    assert infer_environment(plain, [{"language": "js", "code": "for (;;) {}"}]) == "node"
    assert infer_environment(plain) == "python"
    assert infer_environment(lesson("document_task", title="Write a memo")) == "documents"


def test_script_samples_reads_sections_and_context_like_objects():
    samples = script_samples(SCRIPT_JSON)
    assert [(s["section"], s["language"]) for s in samples] == [("demo", "bash"), ("exercise", "dockerfile")]
    assert script_samples(json.dumps(SCRIPT_JSON)) == samples
    assert script_samples(None) == [] and script_samples("not json") == []

    class Ctx:
        demo_samples = [type("S", (), {"code": "ls -la", "language": "bash"})()]
        exercise_samples = []

    assert script_samples(Ctx()) == [{"section": "demo", "language": "bash", "code": "ls -la"}]


# ------------------------------------------------------------ reuse on resume


async def test_unchanged_lesson_reuses_saved_spec(tmp_path):
    storage = LocalFileStorage(tmp_path)
    builder, fake = make_builder(docker_draft(), storage=storage)
    first = await builder.build(lesson(), SCRIPT_JSON, subject="Docker", slug="docker")
    assert len(fake.calls) == 1 and not first.reused

    again = await builder.build(lesson(), SCRIPT_JSON, subject="Docker", slug="docker")
    assert len(fake.calls) == 1  # hit: no LLM call
    assert again.reused and again.spec == first.spec and again.cost_usd == 0
    assert again.storage_key == sandbox_spec_key("docker", "s01e02")


async def test_changed_script_config_or_force_rebuilds(tmp_path):
    storage = LocalFileStorage(tmp_path)
    builder, fake = make_builder(docker_draft(), docker_draft(), docker_draft(), storage=storage)
    await builder.build(lesson(), SCRIPT_JSON, subject="Docker", slug="docker")

    changed = json.loads(json.dumps(SCRIPT_JSON))
    changed["sections"][0]["samples"][0]["code"] = "docker build -t registry:5000/web:2 ."
    assert not (await builder.build(lesson(), changed, subject="Docker", slug="docker")).reused
    assert len(fake.calls) == 2  # changed script samples: miss

    forced = await builder.build(lesson(), changed, subject="Docker", slug="docker", force=True)
    assert not forced.reused and len(fake.calls) == 3  # force: miss

    other, other_fake = make_builder(docker_draft(), storage=storage, allow_dind=True)
    assert not (await other.build(lesson(), changed, subject="Docker", slug="docker")).reused
    assert len(other_fake.calls) == 1  # sandbox config (allow_dind, limits) is part of the fingerprint


async def test_fallback_spec_is_not_reused(tmp_path):
    storage = LocalFileStorage(tmp_path)
    builder, fake = make_builder(docker_draft(image="evil/miner:latest"), docker_draft(), storage=storage)
    first = await builder.build(lesson(), SCRIPT_JSON, slug="docker")
    assert first.source == "fallback"
    again = await builder.build(lesson(), SCRIPT_JSON, slug="docker")
    assert not again.reused and again.source == "llm" and len(fake.calls) == 2
