"""Unit tests for the dev catalogue seed: course file discovery and the prod refusal (no database)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.learning.dev_seed import DevSeedRefused, course_files, sync_dev_catalogue


def _write_course(root: Path, slug: str) -> None:
    spec = root / slug / "spec"
    spec.mkdir(parents=True)
    (spec / "course.json").write_text("{}", encoding="utf-8")


def test_course_files_finds_only_spec_course_json(tmp_path: Path) -> None:
    _write_course(tmp_path, "docker")
    _write_course(tmp_path, "devops")
    (tmp_path / "stray").mkdir()
    (tmp_path / "stray" / "course.json").write_text("{}", encoding="utf-8")  # not under spec/

    assert [path.parent.parent.name for path in course_files(tmp_path)] == ["devops", "docker"]


def test_prod_profile_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    config = load_config("dev", env={}).model_copy(update={"profile": "prod"})

    with pytest.raises(DevSeedRefused, match="prod profile"):
        asyncio.run(sync_dev_catalogue(config, tmp_path))
