"""Task 2.4: example tests for the committed Default_Branding (Req 3.1-3.5, 3.8, 3.10).

- Every Req 3.2 value and the Req 3.3 Theme_Tokens in ``config/branding/default.json``, checked
  against the requirement text and against the Reference_Design sources (``design/luim/app.js``
  and ``design/luim/style.css``) where the requirement says "equal to the Reference_Design".
- The image paths, and the committed values passing the field constraints and the Contrast_Check.
- No Reference_Design learner data in the Default_Branding (Req 3.8).
- No Default_Branding value as a string or colour literal in backend or frontend component code
  (Req 3.4).
- The real files: ``icon_owner`` set, every referenced image passing the CI check, and the real
  Default_Branding loading through the configured paths. These fail on purpose, naming
  ``design/luim/assets/logo.png`` or ``fields.icon_owner``, until the operator completes
  checkpoint 6 (steps 1 and 4). They are never skipped.

Property 43 is in ``test_defaults_property.py``; the CI check examples are in
``test_check_images.py``.
"""

from __future__ import annotations

import ast
import io
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ddi_ai.branding import defaults
from ddi_ai.branding import fields as f
from ddi_ai.branding.check_images import EXIT_OK, run
from ddi_ai.branding.defaults import (
    DefaultBrandingError,
    DefaultImage,
    check_image_file,
    image_path_problem,
    load_configured_default_branding,
    load_default_branding,
)
from ddi_ai.branding.fields import FieldKind
from ddi_ai.branding.pairs import contrast_check
from ddi_ai.branding.text import text_problem
from ddi_ai.config.schema import BrandingSection
from tests.fixtures.branding.default_tree import (
    DEFAULT_FILE_REL,
    REAL_DEFAULT_FILE,
    TEST_ICON_OWNER,
    real_document,
    write_default_branding_tree,
)

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "design" / "luim"
APP_JS = (REFERENCE / "app.js").read_text("utf-8")
STYLE_CSS = (REFERENCE / "style.css").read_text("utf-8")

LOGO_FILE = "design/luim/assets/Luim-moving-logo.gif"  # the committed Default logo (animated GIF)
BRAND_FILE = "design/luim/assets/brand.png"

CHECKPOINT_LOGO_HINT = (
    "Add the owner's Logo as design/luim/assets/logo.png (at most 2,097,152 bytes and 4096 px per "
    "side; checkpoint 6, step 4)."
)
CHECKPOINT_OWNER_HINT = (
    "Set fields.icon_owner in config/branding/default.json to the name of the Menu_Icon owner "
    "(1-80 characters; checkpoint 6, step 1, Open Question 1)."
)


def _fields() -> dict[str, Any]:
    return real_document()["fields"]


# --------------------------------------------------------------------------- #
# Reference_Design sources
# --------------------------------------------------------------------------- #


def _search(pattern: str, text: str = APP_JS) -> re.Match[str]:
    match = re.search(pattern, text, re.S)
    assert match is not None, f"Reference_Design no longer matches {pattern!r}"
    return match


def _reference_home() -> dict[str, Any]:
    """The Home view texts of ``design/luim/app.js`` (Req 3.2 "equal to the Reference_Design")."""
    heading = _search(r'<div class="welcome"><div><h2>(.*?)</h2>').group(1)
    # The decorative ✦ glyph sits in its own span; the learner's name becomes {name}.
    greeting = re.sub(r"<span[^>]*>.*?</span>", "", heading).strip().replace("Samuel", "{name}")
    hero = _search(
        r'<div class="hero-copy"><div class="eyebrow">(.*?)</div><h1>(.*?)<br><em>(.*?)</em></h1>'
        r'<p>(.*?)</p><div class="features">(.*?)</div>'
    )
    # Each feature is "<glyph> <text>"; the glyph is decorative.
    features = [item.split(" ", 1)[1] for item in re.findall(r"<span>(.*?)</span>", hero.group(5))]
    milestone = _search(r"localStorage\.getItem\('luim-goal'\)\|\|'(.*?)'").group(1)
    quote = _search(r'<div class="quote">\u201c(.*?)\u201d<small>(.*?)</small>')
    return {
        "greeting": greeting,
        "hero_eyebrow": hero.group(1),
        "hero_headline": hero.group(2),
        "hero_highlight": hero.group(3),
        "hero_lead": hero.group(4),
        "hero_features": features,
        "milestone_default": milestone,
        "quote_text": quote.group(1),
        "quote_attribution": quote.group(2),
    }


def _reference_topics() -> list[dict[str, str]]:
    """The four Home idea cards, then the four extra Explore cards, in file order."""
    found = re.findall(r"\['([^']+)','([^']+)','(#[0-9a-fA-F]{6})'\]", APP_JS)
    return [{"label": label, "glyph": glyph, "tint": tint.lower()} for glyph, label, tint in found]


def _reference_tokens() -> dict[str, str]:
    root = _search(r":root\{([^}]*)\}", STYLE_CSS).group(1)
    variables = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", root))
    names = {"background": "bg", "panel": "panel", "line": "line", "text": "text", "muted": "muted",
             "accent": "gold", "accent_2": "gold2"}
    return {token: variables[var].lower() for token, var in names.items()}


def _reference_course_titles() -> list[str]:
    line = re.search(r"^let courses=.*$", APP_JS, re.M)
    assert line is not None, "the sample course list is no longer in design/luim/app.js"
    titles = re.findall(r"title:'([^']*)'", line.group(0))
    assert titles, "no sample courses found in design/luim/app.js"
    return titles


# --------------------------------------------------------------------------- #
# Req 3.1-3.3: the committed values
# --------------------------------------------------------------------------- #


def test_file_has_every_branding_field_and_no_locks() -> None:
    doc = real_document()
    assert list(doc) == ["schema_version", "fields", "locked_fields"]
    assert doc["schema_version"] == defaults.SCHEMA_VERSION == 1
    assert set(doc["fields"]) == set(f.VALUE_FIELDS)
    assert doc["locked_fields"] == []


def test_req_3_2_values_from_the_requirement() -> None:
    fields = _fields()
    expected = {
        "product_name": "Luim",
        "wordmark_dot": True,
        "tagline": "Learn. Explore. Master.",
        "footer_text": "Built around your curiosity.",
        "workspace_label": "Your workspace",
        "workspace_subtitle": "Personal workspace",
        "promo_kicker": "A little more possibility",
        "promo_title": "Make room for curiosity.",
        "promo_body": "Your next skill starts with a question.",
        "promo_cta": "Create something new",
        "assistant_name": "Luim",
        "logo_alt": "Luim, LEARN \u2022 EXPLORE \u2022 MASTER",
        "font_body": "DM Sans",
        "font_heading": "Manrope",
        "font_wordmark": "Georgia",
    }
    assert {name: fields[name] for name in expected} == expected
    assert fields["brand_mark_alt"] == fields["product_name"]


def test_req_3_2_values_equal_the_reference_design() -> None:
    fields = _fields()
    reference = _reference_home()
    assert reference["greeting"] == "Good to see you, {name}"
    assert {name: fields[name] for name in reference} == reference
    # No decorative glyphs in the promo and greeting texts.
    for name in ("greeting", "promo_kicker", "promo_title", "promo_body", "promo_cta"):
        assert "\u2726" not in fields[name] and "\u2727" not in fields[name], name


def test_req_3_2_inspiration_topics_equal_the_reference_design() -> None:
    topics = _reference_topics()
    assert len(topics) == 8
    # Table A: no topic tint needed a Req 29.2 adjustment, so every tint is the reference value.
    assert _fields()["inspiration_topics"] == topics


def test_req_3_3_theme_tokens() -> None:
    fields = _fields()
    expected = {
        "background": "#070a10",
        "panel": "#10151f",
        "line": "#252b37",
        "text": "#f6f3ed",
        "muted": "#9099ab",
        "accent": "#edcf8b",
        "accent_2": "#b88b44",
    }
    assert {name: fields[name] for name in f.THEME_TOKENS} == expected
    # Table A: no Theme_Token needed adjustment, so each equals its style.css variable exactly.
    assert _reference_tokens() == expected


def test_image_paths() -> None:
    fields = _fields()
    assert fields["logo"] == {"file": LOGO_FILE}
    assert fields["brand_mark"] == {"file": BRAND_FILE}
    assert fields["hero_art"] == {"file": BRAND_FILE}
    for name in f.ASSET_FIELDS:
        file = fields[name]["file"]
        assert image_path_problem(file, allow_gif=name == "logo") is None, (name, file)
        assert (REPO / file).resolve().is_relative_to(REPO.resolve())


def test_committed_values_pass_constraints_and_contrast(tmp_path: Path) -> None:
    """Req 3.1: with an owner filled in and synthetic images, the committed values load unchanged."""
    tree = write_default_branding_tree(tmp_path)
    loaded = load_default_branding(tree.default_file, tree.asset_root)
    committed = _fields()
    for name in f.VALUE_FIELDS:
        if name == "icon_owner" and not committed[name]:
            assert loaded.value(name) == TEST_ICON_OWNER
            continue
        # Already in stored form (NFC text, lower-case colours).
        assert loaded.value(name) == committed[name], name
    assert loaded.locked_fields == ()
    tokens = {name: committed[name] for name in f.THEME_TOKENS}
    assert contrast_check(tokens, committed["inspiration_topics"]) == []


# --------------------------------------------------------------------------- #
# Req 3.8: no Reference_Design learner data
# --------------------------------------------------------------------------- #


def test_no_reference_design_learner_data() -> None:
    doc = real_document()
    text = json.dumps(doc, ensure_ascii=False)
    for name in ("Samuel", "Kondey"):
        assert name not in text, name
    assert re.search(r"\bSK\b", text) is None
    assert "3 of 7" not in text
    assert re.search(r"streak", text, re.I) is None
    labels = {topic["label"] for topic in doc["fields"]["inspiration_topics"]}
    # Sample course titles (a title that is also a Reference_Design topic label is that topic).
    for title in _reference_course_titles():
        if title not in labels:
            assert title not in text, title
    # Topics are cards only: no course data such as progress, level or length.
    for topic in doc["fields"]["inspiration_topics"]:
        assert set(topic) == set(f.TOPIC_KEYS)


# --------------------------------------------------------------------------- #
# Req 3.4: no Default value literal in component code
# --------------------------------------------------------------------------- #

# Literal string constants that equal a Default value by coincidence: (file, literal) -> why.
LITERAL_ALLOWLIST: dict[tuple[str, str], str] = {
    ("ddi_ai/agents/domains.py", "Mathematics"): "domain profile display name used for subject classification",
    # Req 1.4 requires the app.name default "LUIM"; the Default icon_owner is also "LUIM" by coincidence.
    ("ddi_ai/config/schema.py", "LUIM"): "app.name default (Req 1.4), not a Default_Branding copy",
    # Req 5.1 fixes the clone description prefix; it is not a Default_Branding copy.
    ("ddi_ai/api/routers/voice_verification.py", "LUIM voice profile "): "fixed voice clone prefix (Req 5.1)",
    ("ddi_ai/api/main.py", "Run the LUIM API (uvicorn)."): "developer CLI help text, not brand copy",
    ("ddi_ai/config/env_names.py", "LUIM_"): "environment variable prefix constant, not brand copy",
    ("ddi_ai/config/loader.py", "Validate or show LUIM configuration."): "developer CLI help text, not brand copy",
    (
        "ddi_ai/orchestrator/agent.py",
        "Run the LUIM orchestrator (live research in UNDERSTAND; later phases are placeholders).",
    ): "developer CLI help text, not brand copy",
    (
        "ddi_ai/video_pipeline/icons.py",
        "generated text badge (LUIM; brand-kit colours; no third-party artwork)",
    ): "licence text written to the icon manifest, not brand copy",
}

# Frontend identifiers that contain a Default value and are not Default_Branding copy:
# (file, identifier) -> why. A match is excused only when the whole identifier around it is listed
# for that file.
_STORAGE_KEY_REASON = "LUIM storage key prefix constant (Req 6.8, 6.9), not Default_Branding copy"
FRONTEND_IDENTIFIER_ALLOWLIST: dict[tuple[str, str], str] = {
    ("frontend/src/storage/keys.ts", "LUIM_PREF_PREFIX"): _STORAGE_KEY_REASON,
    ("frontend/src/storage/keys.ts", "LUIM_SIDEBAR_PREFIX"): _STORAGE_KEY_REASON,
    ("frontend/src/storage/keys.ts", "LUIM_VOICE_PREFIX"): _STORAGE_KEY_REASON,
    ("frontend/src/storage/migrateKeys.ts", "LUIM_PREF_PREFIX"): _STORAGE_KEY_REASON,
    ("frontend/src/storage/migrateKeys.ts", "LUIM_SIDEBAR_PREFIX"): _STORAGE_KEY_REASON,
    ("frontend/src/storage/migrateKeys.ts", "LUIM_VOICE_PREFIX"): _STORAGE_KEY_REASON,
    ("frontend/index.html", "Luim"): (
        "first-paint title before JS; the document title is set at runtime from the branding (useDocumentTitle)"
    ),
    ("frontend/src/pages/newCourse/CourseOptionsFields.tsx", "Hands-on labs"): "feature label, not brand copy",
}

# Environment variable names (LUIM_PROFILE, LUIM__SECTION__KEY) are configuration keys, not brand copy,
# so they are removed before matching; any other "LUIM" text still counts.
ENV_VARIABLE_NAME = re.compile(r"\bLUIM__?[A-Z0-9_]+\b")

FRONTEND_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".css", ".html"})
TEST_DIRS = frozenset({"__tests__", "__mocks__", "test", "tests", "e2e", "fixtures", "mocks"})
TEST_NAME = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|^setupTests\.")

_BLOCK_COMMENT = re.compile(r"(^|[\s{;(,])/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"^[ \t]*//.*$", re.M)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _default_literals() -> tuple[frozenset[str], frozenset[str]]:
    """(text values, colour values) of the committed Default_Branding.

    Fonts are left out: they are Allowed_Font_List names that the font manifest, the
    ``@font-face`` rules and the fallback stacks must name. Booleans are not literals.
    """
    texts: set[str] = set()
    colours: set[str] = set()
    for name, value in _fields().items():
        kind = f.FIELDS[name].kind
        if kind is FieldKind.TEXT and value:
            texts.add(value)
        elif kind is FieldKind.TEXT_LIST:
            texts.update(item for item in value if item)
        elif kind is FieldKind.COLOUR:
            colours.add(value.lower())
        elif kind is FieldKind.TOPICS:
            for topic in value:
                texts.add(topic["label"])
                colours.add(topic["tint"].lower())
        elif kind is FieldKind.ASSET:
            texts.add(value["file"])
    return frozenset(texts), frozenset(colours)


def _colour_patterns(colours: frozenset[str]) -> dict[str, re.Pattern[str]]:
    return {c: re.compile(rf"(?<![0-9A-Za-z_])#{c[1:]}(?![0-9A-Fa-f])", re.I) for c in colours}


def _python_strings(path: Path) -> Iterator[tuple[int, str]]:
    """``(line, value)`` of every string constant that is not a docstring."""
    tree = ast.parse(path.read_text("utf-8-sig"), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.lineno, node.value


def _keep_newlines(match: re.Match[str]) -> str:
    lead = match.group(1) if match.re is _BLOCK_COMMENT else ""
    return lead + "\n" * match.group(0).count("\n")


def _frontend_code(path: Path) -> str:
    """The file with comments removed and line numbers kept."""
    text = path.read_text("utf-8-sig")
    text = _HTML_COMMENT.sub(_keep_newlines, text)
    text = _BLOCK_COMMENT.sub(_keep_newlines, text)
    return _LINE_COMMENT.sub("", text)


def _frontend_files() -> Iterator[Path]:
    src = REPO / "frontend" / "src"
    for path in sorted(src.rglob("*")):
        rel_parts = path.relative_to(src).parts
        if not path.is_file() or path.suffix not in FRONTEND_SUFFIXES:
            continue
        if TEST_DIRS.intersection(rel_parts) or TEST_NAME.search(path.name):
            continue
        yield path
    index = REPO / "frontend" / "index.html"
    if index.is_file():
        yield index


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def _blank_env_variable_names(text: str) -> str:
    """Replace each environment variable name with spaces, keeping offsets and line numbers."""
    return ENV_VARIABLE_NAME.sub(lambda match: " " * len(match.group(0)), text)


_IDENTIFIER_CHAR = re.compile(r"[A-Za-z0-9_$]")


def _identifier_around(code: str, start: int, length: int) -> str:
    """The whole identifier-like word that contains ``code[start:start + length]``."""
    left = start
    while left > 0 and _IDENTIFIER_CHAR.match(code[left - 1]):
        left -= 1
    right = start + length
    while right < len(code) and _IDENTIFIER_CHAR.match(code[right]):
        right += 1
    return code[left:right]


def test_no_default_value_literal_in_component_code() -> None:
    texts, colours = _default_literals()
    patterns = _colour_patterns(colours)
    findings: list[str] = []

    backend = sorted((REPO / "ddi_ai").rglob("*.py"))
    assert backend, "no backend sources found"
    for path in backend:
        rel = _rel(path)
        for line, literal in _python_strings(path):
            scanned = _blank_env_variable_names(literal)
            for value in texts:
                if value in scanned and LITERAL_ALLOWLIST.get((rel, literal)) is None:
                    findings.append(f"{rel}:{line}: {value!r} in {literal[:80]!r}")
            for colour, pattern in patterns.items():
                if pattern.search(scanned):
                    findings.append(f"{rel}:{line}: colour {colour} in {literal[:80]!r}")

    frontend = list(_frontend_files())
    assert frontend, "no frontend sources found"
    for path in frontend:
        rel = _rel(path)
        code = _blank_env_variable_names(_frontend_code(path))
        for value in texts:
            start = code.find(value)
            while start != -1:
                identifier = _identifier_around(code, start, len(value))
                if FRONTEND_IDENTIFIER_ALLOWLIST.get((rel, identifier)) is None:
                    line = code.count("\n", 0, start) + 1
                    findings.append(f"{rel}:{line}: {value!r}")
                start = code.find(value, start + 1)
        for colour, pattern in patterns.items():
            for match in pattern.finditer(code):
                findings.append(f"{rel}:{code.count(chr(10), 0, match.start()) + 1}: colour {colour}")

    assert not findings, (
        "Default_Branding values must come from config/branding/default.json, not from literals "
        "in component code (Req 3.4):\n" + "\n".join(sorted(set(findings)))
    )


# --------------------------------------------------------------------------- #
# The real files (checkpoint 6). These fail, naming the path or field, until the operator acts.
# --------------------------------------------------------------------------- #


def test_real_icon_owner_is_set() -> None:
    owner = _fields()["icon_owner"]
    if not isinstance(owner, str) or owner.strip() == "":
        pytest.fail(f"{DEFAULT_FILE_REL}: fields.icon_owner is empty. {CHECKPOINT_OWNER_HINT}", pytrace=False)
    rule = text_problem(owner, f.FIELDS["icon_owner"].min_len or 0, f.FIELDS["icon_owner"].max_len or 0)
    assert rule is None, f"{DEFAULT_FILE_REL}: fields.icon_owner breaks {rule}. {CHECKPOINT_OWNER_HINT}"


def test_real_brand_image_passes_the_image_checks() -> None:
    result = check_image_file("brand_mark", BRAND_FILE, REPO)
    if not isinstance(result, DefaultImage):
        pytest.fail(result.line(), pytrace=False)
    assert result.path == (REPO / BRAND_FILE).resolve()


def test_real_check_images_passes() -> None:
    """``python -m ddi_ai.branding.check_images`` on the repository (Req 3.10)."""
    section = BrandingSection()
    out, err = io.StringIO(), io.StringIO()
    code = run(
        section.default_file,
        section.asset_root,
        max_bytes=section.asset_max_bytes,
        max_px=section.asset_max_px,
        out=out,
        err=err,
        base=REPO,
    )
    if code != EXIT_OK:
        hint = f"\n{CHECKPOINT_LOGO_HINT}" if LOGO_FILE in out.getvalue() else ""
        pytest.fail(
            f"Default_Branding image check failed (exit {code}):\n{out.getvalue()}{err.getvalue()}{hint}",
            pytrace=False,
        )


@pytest.mark.real_default_branding
def test_real_marker_keeps_the_configured_paths() -> None:
    default_file, asset_root = defaults.configured_paths(BrandingSection())
    assert default_file.resolve() == REAL_DEFAULT_FILE.resolve()
    assert asset_root.resolve() == REPO.resolve()


@pytest.mark.real_default_branding
def test_real_default_branding_loads() -> None:
    """Startup's load (Req 3.5) on the committed file and images."""
    try:
        loaded = load_configured_default_branding(BrandingSection())
    except DefaultBrandingError as exc:
        hints = []
        if any(problem.path == LOGO_FILE for problem in exc.problems):
            hints.append(CHECKPOINT_LOGO_HINT)
        if any(problem.field == "icon_owner" for problem in exc.problems):
            hints.append(CHECKPOINT_OWNER_HINT)
        listed = "\n".join(problem.line() + f" (field {problem.field})" for problem in exc.problems)
        pytest.fail(f"{exc}\n{listed}\n" + "\n".join(hints), pytrace=False)
    assert loaded.path.resolve() == REAL_DEFAULT_FILE.resolve()
    assert loaded.value("logo") == {"file": LOGO_FILE}
    assert loaded.default_version == defaults.default_version_of(REAL_DEFAULT_FILE.read_bytes())
