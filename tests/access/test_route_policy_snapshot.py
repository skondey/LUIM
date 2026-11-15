"""Route policy table of the production app (paid-access task 7.19; Req 7.8).

Builds the app like ``ddi_ai.api.app`` does (no database: test config, in-memory
stores, no readiness checks), then checks that every route declares exactly one
access Policy and that the method/path/policy table matches the committed
snapshot. Record or refresh the snapshot with ``LUIM_UPDATE_SNAPSHOT=1`` (the
deprecated ``DDI_UPDATE_SNAPSHOT=1`` still works).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.access.model import Policy  # noqa: E402
from ddi_ai.access.registry import RouteEntry, check_route_policies, route_table  # noqa: E402
from ddi_ai.api.app import build_app  # noqa: E402
from ddi_ai.api.routers import ROUTERS  # noqa: E402
from ddi_ai.config.env_names import read  # noqa: E402
from tests.unit.api_helpers import make_config  # noqa: E402

SNAPSHOT = Path(__file__).with_name("route_policies.snapshot.json")


@pytest.fixture
def app():
    return build_app(make_config(), environ={}, readiness_checks=[])


def _method(entry: RouteEntry) -> str:
    return ",".join(entry.methods) if entry.methods else entry.kind.upper()


def _resolver(fn: Any) -> str | None:
    if fn is None:
        return None
    return getattr(fn, "__qualname__", None) or type(fn).__name__


def describe(policy: Policy) -> dict[str, Any]:
    """Stable, JSON-friendly description of a Policy (resolvers by qualified name)."""
    return {
        "public": policy.public,
        "roles": sorted(policy.roles),
        "entitlement": _resolver(policy.entitlement),
        "owner": _resolver(policy.owner),
        "production": policy.production,
        "allow_unverified": policy.allow_unverified,
        "allow_terms_pending": policy.allow_terms_pending,
        "allow_mfa_pending": policy.allow_mfa_pending,
    }


def policy_table(app) -> list[dict[str, Any]]:
    rows = [{"method": _method(e), "path": e.path, "policy": describe(e.policy)} for e in route_table(app)]
    return sorted(rows, key=lambda row: (row["path"], row["method"]))


def test_every_route_has_exactly_one_policy(app) -> None:
    problems = check_route_policies(app)
    assert problems == [], "\n".join(f"{p.label}: {p.problem}" for p in problems)

    # Every router in ROUTERS is mounted, and each of its routes declares one policy on its own.
    app_routes = {(_method(e), e.path) for e in route_table(app)}
    for router in ROUTERS:
        assert check_route_policies(router) == []
        for entry in route_table(router):
            assert (_method(entry), entry.path) in app_routes, f"{entry.label} is not mounted in the app"


def _keyed(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {f"{row['method']} {row['path']}": row["policy"] for row in rows}


def test_route_policy_table_matches_snapshot(app) -> None:
    table = policy_table(app)
    if read(os.environ, "UPDATE_SNAPSHOT") == "1" or not SNAPSHOT.exists():
        SNAPSHOT.write_text(json.dumps(table, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip("recorded snapshot; review and commit it")

    expected = _keyed(json.loads(SNAPSHOT.read_text(encoding="utf-8")))
    actual = _keyed(table)
    added = sorted(actual.keys() - expected.keys())
    removed = sorted(expected.keys() - actual.keys())
    changed = sorted(k for k in actual.keys() & expected.keys() if actual[k] != expected[k])
    lines = [f"+ {k}: {actual[k]}" for k in added]
    lines += [f"- {k}: {expected[k]}" for k in removed]
    lines += [f"~ {k}: {expected[k]} -> {actual[k]}" for k in changed]
    assert not lines, (
        "route policy table differs from tests/access/route_policies.snapshot.json "
        "(rerun with LUIM_UPDATE_SNAPSHOT=1 after review):\n" + "\n".join(lines)
    )
