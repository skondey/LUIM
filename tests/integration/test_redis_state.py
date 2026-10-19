"""RedisStateManager against the real Redis from docker-compose (task 4.2).

Uses the configured ``redis.url`` (127.0.0.1:6380 by default), a unique key
prefix per test module, and deletes every key it created. Skips if Redis is
unreachable.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
import redis

from ddi_ai.config.loader import load_config
from ddi_ai.config.settings import get_settings
from ddi_ai.orchestrator.agent import (
    OrchestratorAgent,
    SimulatedCrash,
    crash_handler,
    main,
)
from ddi_ai.orchestrator.state_manager import RedisStateManager, StateStoreError
from ddi_ai.utils.urls import mask_url

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def redis_client():
    url = get_settings().redis_url
    client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    try:
        client.ping()
    except (redis.exceptions.RedisError, OSError) as exc:
        client.close()
        pytest.skip(f"Redis not reachable at {mask_url(url)} ({type(exc).__name__})")
    yield client
    client.close()


@pytest.fixture
def store(redis_client):
    prefix = f"ddi:test:{uuid4().hex}:"
    manager = RedisStateManager(redis_client, key_prefix=prefix, ttl_seconds=600)
    yield manager
    for key in redis_client.scan_iter(match=f"{prefix}*"):
        redis_client.delete(key)


@pytest.fixture(scope="module")
def config():
    return load_config("test", env={})


def test_round_trip_and_ttl(config, store, redis_client):
    result = OrchestratorAgent(config, state_manager=store).generate_course("Docker", mode="auto")
    run, state = store.load(result.run.id)
    assert run.to_dict() == result.run.to_dict()
    assert state == result.state
    assert store.list_run_ids() == [run.id]

    key = f"{store.key_prefix}{run.id}"
    assert 0 < redis_client.ttl(key) <= 600
    # nothing secret-looking ends up in the stored document
    payload = redis_client.get(key).decode()
    assert "api_key" not in payload and "password" not in payload

    assert store.delete(run.id) is True
    assert store.load(run.id) is None


def test_crash_and_resume_through_redis(config, store):
    run_id = uuid4()
    with pytest.raises(SimulatedCrash):
        OrchestratorAgent(
            config, handlers={"spec": crash_handler()}, state_manager=store
        ).generate_course("Docker", mode="auto", run_id=run_id)

    saved, _ = store.load(run_id)
    assert saved.checkpoint.completed_task_ids == ["understand"]

    result = OrchestratorAgent(config, state_manager=store).resume(run_id)
    assert result.run.status == "completed"
    assert result.run.checkpoint.completed_task_ids == ["understand", "spec", "execute", "deliver"]


def test_unreachable_redis_fails_fast(config, capsys):
    bad = config.model_copy(update={"redis": config.redis.model_copy(update={"url": "redis://127.0.0.1:1/0"})})
    manager = RedisStateManager(url=bad.redis.url, socket_timeout=1)
    with pytest.raises(StateStoreError):
        manager.ping()
    manager.close()

    assert main(["--program", "Docker", "--state", "redis"], config=bad) == 2
    assert "checkpoint store unavailable" in capsys.readouterr().err
