"""Dev catalogue seed: publish the storage courses and list the Plan courses for sale (idempotent).

    python -m ddi_ai.learning.dev_seed [--profile dev] [--courses-dir storage/courses]

For each ``storage/courses/<slug>/spec/course.json``:

* the ``courses`` row is created, or updated from the file, with status ``published``. The
  file on disk is not changed; the flat status column is what the Catalogue reads.
* the ``course_listings`` row is kind ``catalogue``. ``for_sale`` is true when a valid
  per-course Plan from the profile (``billing.plans``) names the slug. Prices and Plan ids
  come from that config only; nothing is invented here.

Running it again leaves the database as it was. A slug that already holds a custom course
listing is skipped and reported. The prod profile is refused: publishing and listing are
operator decisions there.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from ddi_ai.billing.catalogue import course_plans
from ddi_ai.billing.plans import load_plans
from ddi_ai.config.loader import AppConfig, load_config
from ddi_ai.db.session import get_async_engine, get_async_sessionmaker
from ddi_ai.db.tables import CourseListing as CourseListingRow
from ddi_ai.models.course import Course
from ddi_ai.storage._db import revalidate
from ddi_ai.storage.course_repository import CourseRepository
from ddi_ai.utils.proactor import use_selector_event_loop_on_windows

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COURSES_DIR = REPO_ROOT / "storage" / "courses"
PUBLISHED = "published"
SYSTEM_ACTOR = "system"


class DevSeedRefused(Exception):
    """The seed does not run in this profile."""


@dataclass
class SeedReport:
    published: list[str] = field(default_factory=list)
    for_sale: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def course_files(courses_dir: Path) -> list[Path]:
    return sorted(courses_dir.glob("*/spec/course.json"))


def load_course_file(path: Path) -> Course:
    return Course.model_validate(json.loads(path.read_text(encoding="utf-8")))


async def _publish(session: AsyncSession, course: Course) -> None:
    """Create the course row, or update it from the file, with status published."""
    repo = CourseRepository(session)
    existing = await repo.get_by_slug(course.slug)
    if existing is None:
        await repo.create(revalidate(course, status=PUBLISHED))
    else:
        await repo.update(revalidate(course, status=PUBLISHED, id=existing.id))


async def _list(session: AsyncSession, slug: str, for_sale: bool) -> bool:
    """Create or update the catalogue listing. False when the slug is a custom course's listing."""
    row = await session.get(CourseListingRow, slug)
    if row is None:
        session.add(
            CourseListingRow(slug=slug, kind="catalogue", for_sale=for_sale, preview_lessons=[], updated_by=SYSTEM_ACTOR)
        )
        return True
    if row.kind != "catalogue":
        return False
    row.for_sale = for_sale
    row.updated_by = SYSTEM_ACTOR
    return True


async def sync_dev_catalogue(
    config: AppConfig,
    courses_dir: Path = DEFAULT_COURSES_DIR,
    *,
    sessionmaker: Callable[[], AsyncSession] | None = None,
) -> SeedReport:
    """Publish every course file and list the ones a valid per-course Plan names. Idempotent.

    ``sessionmaker`` defaults to the configured database; tests pass one for a throwaway database.
    """
    if config.profile == "prod":
        raise DevSeedRefused("the dev catalogue seed does not run in the prod profile")
    plan_slugs = set(course_plans(load_plans(config)[0]))
    maker = sessionmaker or get_async_sessionmaker()
    report = SeedReport()
    for path in course_files(courses_dir):
        course = load_course_file(path)
        for_sale = course.slug in plan_slugs
        async with maker() as session, session.begin():
            if not await _list(session, course.slug, for_sale):
                report.skipped.append(course.slug)
                continue
            await _publish(session, course)
        report.published.append(course.slug)
        if for_sale:
            report.for_sale.append(course.slug)
    return report


async def _run(config: AppConfig, courses_dir: Path) -> SeedReport:
    try:
        return await sync_dev_catalogue(config, courses_dir)
    finally:
        await get_async_engine().dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ddi_ai.learning.dev_seed",
        description="Publish storage courses and list the dev Plan courses for sale (idempotent).",
    )
    parser.add_argument("--profile", default=None, help="config profile (default: DDI_PROFILE, else dev)")
    parser.add_argument("--courses-dir", type=Path, default=DEFAULT_COURSES_DIR, help="course storage root")
    args = parser.parse_args(argv)
    use_selector_event_loop_on_windows()  # psycopg async needs a SelectorEventLoop on Windows
    try:
        report = asyncio.run(_run(load_config(args.profile), args.courses_dir))
    except DevSeedRefused as exc:
        print(f"dev_seed: {exc}", file=sys.stderr)
        return 2
    print(f"published: {', '.join(report.published) or 'none'}")
    print(f"for sale (Plan courses): {', '.join(report.for_sale) or 'none'}")
    if report.skipped:
        print(f"skipped (custom course listing): {', '.join(report.skipped)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
