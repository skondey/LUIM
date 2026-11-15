# Feature: luim-advisor-and-course-creation, Property 16: Answer_Bank access for non-Admins
"""Property test: Answer_Bank access for non-Admins (luim-advisor-and-course-creation task 8.3).

**Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.6**

Property 16: for any role other than Admin and any spelling of an Answer_Bank path (letter
case, trailing dots, trailing spaces, folder dots), the course file route answers 404 with
the same body as a missing file. The non-Admin asset listing has no Answer_Bank key. An
Admin's request for the same path is not refused by the access rule.

Two groups of spellings are checked:

* Spellings that path validation accepts (letter case, one trailing dot on the folder or on
  the file name). The route reaches the access rule and must answer 404 with the missing-file
  body for Authors and Learners.
* Spellings that path validation refuses before the access rule runs (trailing spaces, doubled
  dots). These get HTTP 422, not 404. The test checks the 422 status, no redirect and no
  answer content.

Helpers reused from ``tests/api/test_course_files_answer_keys.py``: the environment builder,
the course entitlements, the answer-key writer, the user setup and the file URL builder.
"""

from __future__ import annotations

import string

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from ddi_ai.api.routers.courses import _canonical_asset, is_restricted_asset  # noqa: E402
from tests.api.test_course_files_answer_keys import (  # noqa: E402
    ANSWER_KEYS,
    ANSWER_MARKER,
    LESSON_FILE,
    _answer_key,
    _url,
    people,
)
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import SLUG, make_course  # noqa: E402

MISSING_PATH = "notes/missing-file.md"
CASE_FLAGS = 60  # longest spelling is about 44 characters; one flag per character is enough
SEASON_ALPHABET = string.ascii_lowercase + string.digits + "-_"
NON_ADMIN_ROLES = ("learner", "author")
# Test role name -> role claim in the access token (as the other API tests use them).
TOKEN_ROLES = {"learner": "student", "author": "lecturer", "admin": "admin"}

# Strategies ---------------------------------------------------------------

SEASON = st.text(alphabet=SEASON_ALPHABET, min_size=1, max_size=12)
BANK_PATHS = st.one_of(
    st.sampled_from(ANSWER_KEYS),
    SEASON.map(lambda season: f"assessments/question-bank-{season}.json"),
)
CASE_MASK = st.lists(st.booleans(), min_size=CASE_FLAGS, max_size=CASE_FLAGS)
NON_ADMIN = st.sampled_from(NON_ADMIN_ROLES)


def _spell(base: str, case_mask: list[bool], folder_dot: bool, file_dot: bool) -> str:
    """Spell an Answer_Bank path with the given letter case and at most one trailing dot per segment."""
    folder, name = base.rsplit("/", 1)
    if folder_dot:
        folder += "."
    if file_dot:
        name += "."
    spelled = f"{folder}/{name}"
    assert len(spelled) <= len(case_mask)
    return "".join(c.upper() if case_mask[i] else c for i, c in enumerate(spelled))


# Fixtures -----------------------------------------------------------------


@pytest.fixture(scope="module")
def answer_env(tmp_path_factory):
    """A course with answer banks and a lesson file; a learner (entitled), an author and an admin.

    Module-scoped so Hypothesis can run many examples against one set of stored files.
    """
    env = build_env(tmp_path_factory.mktemp("answer_bank_paths"))
    base = f"courses/{SLUG}"
    env.storage.save(f"{base}/spec/course.json", make_course().to_json().encode())
    for key in ANSWER_KEYS:
        env.storage.save(f"{base}/{key}", _answer_key(f"{key}-q1"))
    env.storage.save(f"{base}/{LESSON_FILE}", b"lesson-bytes")
    learner, author, admin = people(env)
    return env, {"learner": learner, "author": author, "admin": admin}


def _headers(env, users: dict[str, str], role: str) -> dict[str, str]:
    return env.auth(users[role], TOKEN_ROLES[role])


# Property 16 -------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(
    base=BANK_PATHS,
    case_mask=CASE_MASK,
    folder_dot=st.booleans(),
    file_dot=st.booleans(),
    role=NON_ADMIN,
)
def test_non_admin_gets_missing_file_answer_for_any_accepted_spelling(
    answer_env, base: str, case_mask: list[bool], folder_dot: bool, file_dot: bool, role: str
) -> None:
    """Req 14.2, 14.4, 14.6: 404 with the missing-file body, no redirect, no answer content."""
    env, users = answer_env
    spelled = _spell(base, case_mask, folder_dot, file_dot)
    # The generator and the access rule agree on what the spelling means.
    assert _canonical_asset(spelled) == base.lower()
    assert is_restricted_asset(spelled)

    headers = _headers(env, users, role)
    missing = env.client.get(_url(MISSING_PATH), headers=headers, follow_redirects=False)
    assert missing.status_code == 404
    response = env.client.get(_url(spelled), headers=headers, follow_redirects=False)

    assert response.status_code == 404, spelled
    assert "location" not in response.headers
    assert response.content == missing.content
    assert ANSWER_MARKER.encode() not in response.content


@settings(max_examples=100, deadline=None)
@given(role=NON_ADMIN)
def test_non_admin_asset_listing_has_no_answer_bank(answer_env, role: str) -> None:
    """Req 14.3: the course detail listing for a non-Admin has no Answer_Bank key."""
    env, users = answer_env
    response = env.client.get(f"/api/courses/{SLUG}", headers=_headers(env, users, role))
    assert response.status_code == 200
    paths = [asset["path"] for asset in response.json()["assets"]]

    assert LESSON_FILE in paths  # the listing is populated, so the check below means something
    assert not any(is_restricted_asset(path) for path in paths)
    assert not set(ANSWER_KEYS) & set(paths)


@settings(max_examples=100, deadline=None)
@given(
    base=BANK_PATHS,
    case_mask=CASE_MASK,
    folder_dot=st.booleans(),
    file_dot=st.booleans(),
)
def test_admin_request_for_any_accepted_spelling_is_not_refused_by_access_rule(
    answer_env, base: str, case_mask: list[bool], folder_dot: bool, file_dot: bool
) -> None:
    """Req 14.1: an Admin's request is not refused by the access rule.

    When the spelled path resolves to a stored file, the route answers the signed 307 redirect
    to the media URL. When it does not, the route answers the same 404 as a missing file, which
    the access rule does not decide for an Admin. The branch depends on the file system, because
    Windows can resolve some spellings to the stored file and other systems cannot.
    """
    env, users = answer_env
    spelled = _spell(base, case_mask, folder_dot, file_dot)
    response = env.client.get(_url(spelled), headers=_headers(env, users, "admin"), follow_redirects=False)

    if env.storage.exists(f"courses/{SLUG}/{spelled}"):
        assert response.status_code == 307, spelled
        assert response.headers["location"].startswith(f"/api/media/f/courses/{SLUG}/")
    else:
        assert response.status_code == 404, spelled


@pytest.mark.parametrize("base", ANSWER_KEYS)
def test_admin_gets_stored_answer_banks_by_their_canonical_path(answer_env, base: str) -> None:
    """Req 14.1: the canonical path of each stored Answer_Bank is served to an Admin (307, not refused)."""
    env, users = answer_env
    response = env.client.get(_url(base), headers=_headers(env, users, "admin"), follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"].startswith(f"/api/media/f/courses/{SLUG}/{base}?")


# Spellings refused by path validation -------------------------------------


@settings(max_examples=100, deadline=None)
@given(
    base=BANK_PATHS,
    case_mask=CASE_MASK,
    refusal=st.sampled_from(["file_space", "folder_space", "file_double_dot", "folder_double_dot"]),
    role=NON_ADMIN,
)
def test_non_admin_is_refused_for_spellings_path_validation_rejects(
    answer_env, base: str, case_mask: list[bool], refusal: str, role: str
) -> None:
    """Req 14.4: trailing spaces and doubled dots never serve an Answer_Bank.

    Path validation answers 422 for these spellings before the access rule runs. The test asserts
    the 422 status, no redirect and no answer content.
    """
    env, users = answer_env
    folder, name = _spell(base, case_mask, False, False).rsplit("/", 1)
    if refusal == "file_space":
        name += " "
    elif refusal == "folder_space":
        folder += " "
    elif refusal == "file_double_dot":
        name += ".."
    else:
        folder += ".."
    spelled = f"{folder}/{name}"

    response = env.client.get(_url(spelled), headers=_headers(env, users, role), follow_redirects=False)

    assert response.status_code == 422, spelled
    assert "location" not in response.headers
    assert ANSWER_MARKER.encode() not in response.content
