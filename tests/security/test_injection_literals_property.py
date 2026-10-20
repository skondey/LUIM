"""Property test for injection-safe queries (design Property 62, Req 19.5).

A fresh in-memory SQLite database (SQLAlchemy Core, stdlib ``sqlite3``) is
seeded per example with rows whose titles are drawn from a pool of SQL
injection payloads, near-misses of those payloads (case, whitespace, quote
changes) and arbitrary text. Filter values come from the same pool, so literal
matches happen often. The expected result of every query is computed here in
Python by exact string equality; the database must return exactly those rows,
its statement text must not depend on the value, and the table must survive.

Sort keys are resolved through ``make_sort_allowlist`` / ``resolve_sort``:
anything other than an allowlisted key (optionally prefixed by ``+``/``-``)
must be rejected with a 422 ``allowlist`` error before any SQL is built, and
allowlisted keys must order the rows as Python would.

NUL is excluded from generated text: it is not an SQL metacharacter and its
handling inside the sqlite3 driver is not what this property is about.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, event, func, select, text

from ddi_ai.security.errors import InputValidationError
from ddi_ai.security.validation import make_sort_allowlist, resolve_sort

metadata = MetaData()
items = Table(
    "items",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("owner", String(32), nullable=False),
    Column("title", String, nullable=False),
    Column("created_at", Integer, nullable=False),
)

SORT_ALLOWLIST = make_sort_allowlist({"title": items.c.title, "created_at": items.c.created_at})
OWNERS = ("alice", "bob")

INJECTION_PAYLOADS = (
    "' OR '1'='1",
    "' OR 1=1 --",
    "\" OR \"\"=\"",
    "'; DROP TABLE items; --",
    "x'); DELETE FROM items; --",
    "' UNION SELECT id, owner, title, created_at FROM items --",
    "admin'--",
    "%",
    "_",
    "%' OR title LIKE '%",
    "\\'",
    "''",
    "1; SELECT * FROM sqlite_master",
    "' AND 1=0 UNION SELECT name FROM sqlite_master --",
    "/* comment */ OR 1=1",
    "?",
    ":title",
    "$1",
    "' || '",
    "char(39) || 'x'",
)


def _variants(payload: str) -> list[str]:
    """Near-misses that a non-literal comparison might wrongly match."""
    return [payload, payload.upper(), payload.lower(), f" {payload}", f"{payload} ", payload.replace("'", '"')]


TITLE_POOL = sorted({v for p in INJECTION_PAYLOADS for v in _variants(p)} | {"normal title", "Normal Title", ""})

sql_text = st.text(
    alphabet=st.one_of(
        st.sampled_from("'\";-/*%_\\()=|?:$@#[]`,. \t\nORANDSELECTUNIONDROPorand01"),
        st.characters(exclude_categories=("Cs",), exclude_characters="\x00"),
    ),
    max_size=40,
)
titles = st.one_of(st.sampled_from(TITLE_POOL), sql_text)

rows_strategy = st.lists(
    st.tuples(st.sampled_from(OWNERS), titles, st.integers(min_value=-1_000, max_value=1_000)),
    max_size=25,
)


def _seeded_engine(rows):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    conn = engine.connect()
    metadata.create_all(conn)
    if rows:
        conn.execute(
            items.insert(),
            [{"id": i, "owner": o, "title": t, "created_at": c} for i, (o, t, c) in enumerate(rows, start=1)],
        )
    conn.commit()
    return engine, conn


def _row_count(conn) -> int:
    return conn.execute(select(func.count()).select_from(items)).scalar_one()


@st.composite
def filter_scenarios(draw):
    rows = draw(rows_strategy)
    seeded = [t for _, t, _ in rows]
    # Half the time query a value that is actually stored, so literal hits occur.
    if seeded and draw(st.booleans()):
        value = draw(st.sampled_from(seeded))
    else:
        value = draw(titles)
    owner = draw(st.sampled_from(OWNERS))
    return rows, value, owner


# Feature: paid-access-security-and-assistant, Property 62: Injection strings are literals
@settings(max_examples=200, deadline=None)
@given(filter_scenarios())
def test_filter_values_are_bound_literals(scenario):
    """Any string used as a filter value returns exactly the records whose field
    equals that literal string, through both expression and textual queries.

    **Validates: Requirements 19.5**
    """
    rows, value, owner = scenario
    engine, conn = _seeded_engine(rows)
    statements: list[tuple[str, object]] = []

    def record(_conn, _cursor, statement, parameters, _context, _executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", record)
    try:
        expected_all = {i for i, (_, t, _) in enumerate(rows, start=1) if t == value}
        expected_owned = {i for i, (o, t, _) in enumerate(rows, start=1) if t == value and o == owner}

        by_expr = set(conn.execute(select(items.c.id).where(items.c.title == value)).scalars())
        by_text = set(conn.execute(text("SELECT id FROM items WHERE title = :title"), {"title": value}).scalars())
        owned = set(
            conn.execute(
                select(items.c.id).where(items.c.owner == owner, items.c.title == value)
            ).scalars()
        )

        assert by_expr == expected_all
        assert by_text == expected_all
        # Scoped query: the payload never widens the result past the owner's literal matches.
        assert owned == expected_owned

        # The value travels only as a parameter; the SQL text is fixed.
        assert len(statements) == 3
        for statement, parameters in statements:
            assert value in tuple(parameters if isinstance(parameters, (tuple, list)) else parameters.values())
        expr_sql, text_sql, owned_sql = (s for s, _ in statements)
        assert text_sql == "SELECT id FROM items WHERE title = ?"
        assert "?" in expr_sql and "?" in owned_sql
        baseline: list[str] = []
        event.remove(engine, "before_cursor_execute", record)
        event.listen(engine, "before_cursor_execute", lambda *a: baseline.append(a[2]))
        conn.execute(select(items.c.id).where(items.c.title == "baseline"))
        conn.execute(select(items.c.id).where(items.c.owner == owner, items.c.title == "baseline"))
        assert baseline == [expr_sql, owned_sql]

        # Nothing was dropped, deleted or added.
        assert _row_count(conn) == len(rows)
    finally:
        conn.close()
        engine.dispose()


SORT_PAYLOADS = (
    "title; DROP TABLE items",
    "title desc",
    "title,(SELECT 1)",
    "created_at--",
    "-created_at; --",
    "TITLE",
    "Title",
    "+-title",
    "--title",
    "title\n",
    " title",
    "id",
    "owner",
    "1",
    "(CASE WHEN 1=1 THEN title ELSE created_at END)",
    "sqlite_master",
    "title' OR '1'='1",
)

sort_values = st.one_of(
    st.sampled_from(SORT_PAYLOADS),
    st.builds(lambda p, k: p + k, st.sampled_from(("", "+", "-")), st.sampled_from(sorted(SORT_ALLOWLIST))),
    st.builds(
        lambda p, k, s: p + k + s,
        st.sampled_from(("", "+", "-")),
        st.sampled_from(sorted(SORT_ALLOWLIST)),
        st.text(min_size=1, max_size=10),
    ),
    st.text(min_size=1, max_size=40),
)


def _expected_key(value: str) -> str | None:
    key = value[1:] if value[:1] in ("+", "-") else value
    return key if key in SORT_ALLOWLIST else None


# Feature: paid-access-security-and-assistant, Property 62: Injection strings are literals
@settings(max_examples=200, deadline=None)
@given(rows_strategy, sort_values)
def test_sort_keys_outside_allowlist_are_rejected(rows, value):
    """Any sort key outside the allowlist is rejected with a 422 ``allowlist``
    error; allowlisted keys order the rows by the mapped column.

    **Validates: Requirements 19.5**
    """
    key = _expected_key(value)
    if key is None:
        with pytest.raises(InputValidationError) as excinfo:
            resolve_sort(SORT_ALLOWLIST, value, default="-created_at")
        assert excinfo.value.status_code == 422
        assert [(f.name, f.rule) for f in excinfo.value.fields] == [("sort", "allowlist")]
        return

    spec = resolve_sort(SORT_ALLOWLIST, value, default="-created_at")
    assert spec.key == key
    assert spec.column is SORT_ALLOWLIST[key]
    assert spec.descending == value.startswith("-")

    engine, conn = _seeded_engine(rows)
    try:
        got = list(conn.execute(select(spec.column).order_by(spec.order_by())).scalars())
        field = 1 if key == "title" else 2
        assert got == sorted((r[field] for r in rows), reverse=spec.descending)
        assert _row_count(conn) == len(rows)
    finally:
        conn.close()
        engine.dispose()
