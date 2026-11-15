"""Dev catalogue seed against a migrated PostgreSQL database (``integration`` marker).

The real course files are copied into a temporary folder, so the seed reads them without
writing to ``storage/``. Each test removes the rows it created.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from ddi_ai.config.loader import load_config
from ddi_ai.db.tables import Course as CourseRow
from ddi_ai.db.tables import CourseListing as CourseListingRow
from ddi_ai.learning.dev_seed import sync_dev_catalogue
from tests.integration.luim_sql import make_envelope, new_user
from tests.integration.sql_auth import delete_users, make_engine, make_sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[2]
SLUGS = ("docker", "devops")

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def maker(migrated_db_url: str):
    engine = make_engine(migrated_db_url, pooled=False)
    sessionmaker = make_sessionmaker(engine)
    yield sessionmaker
    async with sessionmaker() as session, session.begin():
        await session.execute(delete(CourseListingRow).where(CourseListingRow.slug.in_(SLUGS)))
        await session.execute(delete(CourseRow).where(CourseRow.slug.in_(SLUGS)))
    await engine.dispose()


@pytest.fixture
def courses_dir(tmp_path: Path) -> Path:
    for slug in SLUGS:
        target = tmp_path / slug / "spec"
        target.mkdir(parents=True)
        shutil.copy(REPO_ROOT / "storage" / "courses" / slug / "spec" / "course.json", target / "course.json")
    return tmp_path


async def _state(maker) -> tuple[dict[str, str], dict[str, tuple[str, bool]]]:
    async with maker() as session:
        courses = (await session.execute(select(CourseRow).where(CourseRow.slug.in_(SLUGS)))).scalars().all()
        listings = (
            (await session.execute(select(CourseListingRow).where(CourseListingRow.slug.in_(SLUGS))))
            .scalars()
            .all()
        )
    return (
        {c.slug: c.status for c in courses},
        {x.slug: (x.kind, x.for_sale) for x in listings},
    )


async def test_seed_publishes_courses_and_lists_only_the_plan_course(maker, courses_dir) -> None:
    report = await sync_dev_catalogue(load_config("dev", env={}), courses_dir, sessionmaker=maker)

    assert report.published == ["devops", "docker"]
    assert report.for_sale == ["docker"]
    courses, listings = await _state(maker)
    assert courses == {"docker": "published", "devops": "published"}
    assert listings == {"docker": ("catalogue", True), "devops": ("catalogue", False)}


async def test_second_run_changes_nothing(maker, courses_dir) -> None:
    config = load_config("dev", env={})
    await sync_dev_catalogue(config, courses_dir, sessionmaker=maker)
    before = await _state(maker)

    report = await sync_dev_catalogue(config, courses_dir, sessionmaker=maker)

    assert report.skipped == []
    assert await _state(maker) == before


async def test_custom_course_listing_is_skipped_and_its_course_is_not_published(maker, courses_dir) -> None:
    owner = await new_user(maker, make_envelope())
    try:
        async with maker() as session, session.begin():
            session.add(
                CourseListingRow(
                    slug="docker", kind="custom", owner_user_id=owner, for_sale=False,
                    preview_lessons=[], updated_by="system",
                )
            )

        report = await sync_dev_catalogue(load_config("dev", env={}), courses_dir, sessionmaker=maker)

        assert report.skipped == ["docker"] and report.published == ["devops"]
        courses, listings = await _state(maker)
        assert "docker" not in courses
        assert listings["docker"] == ("custom", False)
    finally:
        await delete_users(maker, [owner])
