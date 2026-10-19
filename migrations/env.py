"""Alembic environment.

URL resolution order (first match wins):
1. ``config.attributes["url"]``  - programmatic override (used by tests)
2. ``-x url=...``                - command-line override
3. ``get_settings().database_url`` - normal path (.env / environment)

The URL is converted to the psycopg 3 driver before use. Credentials are never
written to alembic.ini.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

import ddi_ai.db.tables  # noqa: F401  (registers tables on Base.metadata)
from ddi_ai.config.settings import get_settings
from ddi_ai.db.base import Base
from ddi_ai.db.session import CONNECT_ARGS, to_sqlalchemy_url

config = context.config

if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    url = config.attributes.get("url") or context.get_x_argument(as_dictionary=True).get("url")
    if not url:
        url = get_settings().database_url
    return to_sqlalchemy_url(url)


def run_migrations_offline() -> None:
    """Emit SQL to stdout without a DB connection (``alembic upgrade head --sql``)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = config.attributes.get("connection")
    if connectable is not None:
        # Caller supplied an open connection.
        _run_with_connection(connectable)
        return

    section = config.get_section(config.config_ini_section, {})
    # Set directly on the dict (not via config.set_main_option) so '%' in
    # passwords isn't parsed as ConfigParser interpolation.
    section["sqlalchemy.url"] = _database_url()
    engine = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=dict(CONNECT_ARGS),
    )
    try:
        with engine.connect() as connection:
            _run_with_connection(connection)
    finally:
        engine.dispose()


def _run_with_connection(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
