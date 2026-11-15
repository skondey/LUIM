"""End-to-end test gate (task 32.3).

Every test under ``tests/e2e`` is marked ``e2e`` and skipped unless the
environment variable ``LUIM_E2E=1`` (or the deprecated ``DDI_E2E=1``) is set. See
``tests/e2e/README.md``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ddi_ai.config.env_names import read

E2E_DIR = Path(__file__).resolve().parent
ENABLED = read(os.environ, "E2E") == "1"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip = pytest.mark.skip(reason="end-to-end tests are opt-in: set LUIM_E2E=1")
    for item in items:
        if E2E_DIR not in Path(str(item.fspath)).resolve().parents:
            continue
        item.add_marker(pytest.mark.e2e)
        if not ENABLED:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return E2E_DIR.parents[1]
