"""Unit tests for the SQLAlchemy URL helper."""

import pytest

from ddi_ai.db.session import to_sqlalchemy_url

DSN_TAIL = "user:secret@localhost:15432/ddi_ai"


@pytest.mark.parametrize("scheme", ["postgresql", "postgres", "POSTGRESQL"])
def test_plain_scheme_becomes_psycopg(scheme):
    assert to_sqlalchemy_url(f"{scheme}://{DSN_TAIL}") == f"postgresql+psycopg://{DSN_TAIL}"


def test_async_variant():
    assert (
        to_sqlalchemy_url(f"postgresql://{DSN_TAIL}", async_=True)
        == f"postgresql+psycopg_async://{DSN_TAIL}"
    )


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql+psycopg://{DSN_TAIL}",
        f"postgresql+psycopg_async://{DSN_TAIL}",
        f"postgresql+asyncpg://{DSN_TAIL}",
        "sqlite:///tmp.db",
    ],
)
def test_qualified_urls_untouched(url):
    assert to_sqlalchemy_url(url) == url
    assert to_sqlalchemy_url(url, async_=True) == url


def test_query_string_preserved():
    url = f"postgresql://{DSN_TAIL}?sslmode=require"
    assert to_sqlalchemy_url(url) == f"postgresql+psycopg://{DSN_TAIL}?sslmode=require"


def test_missing_scheme_rejected():
    with pytest.raises(ValueError):
        to_sqlalchemy_url("not-a-url")
