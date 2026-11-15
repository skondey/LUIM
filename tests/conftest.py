"""Suite-wide fixtures."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from typing import Any

import pytest
from hypothesis import settings

# CI (.github/workflows/ci.yml) sets HYPOTHESIS_PROFILE=ci. Tests that pass their own
# @settings(max_examples=...) keep that value; the profile changes the defaults only.
settings.register_profile("ci", max_examples=200, deadline=None)
if os.environ.get("HYPOTHESIS_PROFILE"):
    settings.load_profile(os.environ["HYPOTHESIS_PROFILE"])


REAL_DEFAULT_BRANDING = "real_default_branding"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{REAL_DEFAULT_BRANDING}: keep the configured Default_Branding paths (the real "
        "config/branding/default.json and design/luim/assets/) instead of the test tree",
    )


@pytest.fixture(scope="session")
def default_branding_tree(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """A valid Default_Branding tree with synthetic Logo and Brand_Mark (tests/fixtures/branding)."""
    from tests.fixtures.branding.default_tree import write_default_branding_tree

    return write_default_branding_tree(tmp_path_factory.mktemp("default_branding"))


@pytest.fixture(autouse=True)
def _test_default_branding(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point the configured ``branding.default_file``/``asset_root``/``font_manifest`` at the test tree.

    ``create_app()`` and worker start load the Default_Branding through
    ``ddi_ai.branding.defaults.load_configured_default_branding``, which reads both paths through
    ``configured_paths``. Every test therefore loads the generated tree, whatever config object
    it builds, and never depends on the real ``design/luim/assets/logo.png`` or on the operator's
    ``icon_owner``. Tests of the real files call ``load_default_branding`` with explicit paths, or
    carry the ``real_default_branding`` marker.
    """
    if request.node.get_closest_marker(REAL_DEFAULT_BRANDING) is None:
        from ddi_ai.branding import defaults, fonts

        tree = request.getfixturevalue("default_branding_tree")
        paths = (tree.default_file, tree.asset_root)
        monkeypatch.setattr(defaults, "configured_paths", lambda _config_or_section: paths)
        # The startup font check (Req 31.9) reads a test manifest whose files are placeholders,
        # so building the app does not need the operator's DM Sans and Manrope downloads.
        manifest = tree.font_manifest
        monkeypatch.setattr(fonts, "configured_manifest_path", lambda _config_or_section: manifest)
    yield


@pytest.fixture(autouse=True)
def _test_render_source(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run-branding captures read an in-memory Org_Branding and a temporary file storage.

    Every new run captures its Render_Branding_Snapshot (``ddi_ai.branding.render``), including
    the CLI and ``ThreadRunLauncher`` paths. Without this, those tests would need the database.
    Tests of the capture against a real store pass their own store to ``capture_with_store``.
    The storage lives outside ``tmp_path`` so that a test's own directory stays as the test made it.
    """
    from ddi_ai.branding import render
    from ddi_ai.branding.store import InMemoryBrandingStore
    from ddi_ai.storage.files import LocalFileStorage

    store = InMemoryBrandingStore()
    storage = LocalFileStorage(tmp_path_factory.mktemp("render_storage"))

    async def in_memory_source(job: Any) -> Any:
        return await job(store, storage)

    monkeypatch.setattr(render, "run_configured_source", in_memory_source)
    yield


@pytest.fixture(autouse=True)
def _restore_event_loop_policy() -> Iterator[None]:
    """Entry points (``ddi`` CLI, orchestrator ``main``) set a selector policy on Windows; undo it per test."""
    policy = asyncio.get_event_loop_policy()
    yield
    if asyncio.get_event_loop_policy() is not policy:
        asyncio.set_event_loop_policy(policy)


@pytest.fixture(scope="session")
def migrated_store_db_url() -> Iterator[str]:
    """A throwaway database at alembic ``head`` for the branding and learning store tests (luim task 5.8).

    The same pattern as ``tests/integration/conftest.py::migrated_db_url``, which only tests under
    ``tests/integration`` can see. The real ``ddi_ai`` database is never touched, and the tests
    skip when Postgres is unreachable.
    """
    import uuid
    from pathlib import Path

    import psycopg
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.engine import make_url

    from ddi_ai.config.settings import get_settings

    repo_root = Path(__file__).resolve().parents[1]
    base = make_url(get_settings().database_url)

    def dsn(url: Any) -> str:
        return url.set(drivername="postgresql").render_as_string(hide_password=False)

    try:
        admin = psycopg.connect(dsn(base), autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"Postgres not reachable at {base.host}:{base.port} ({type(exc).__name__})")

    name = f"ddi_ai_test_{uuid.uuid4().hex[:12]}"
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            url = dsn(base.set(database=name))
            cfg = Config(str(repo_root / "alembic.ini"))
            cfg.set_main_option("script_location", str(repo_root / "migrations"))
            cfg.attributes["url"] = url
            cfg.attributes["configure_logger"] = False  # don't let fileConfig reset pytest logging
            command.upgrade(cfg, "head")
            yield url
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
