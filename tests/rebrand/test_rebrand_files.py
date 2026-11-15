"""Example cases for rebrand files: the README header, `.dockerignore` and the brand discovery scripts.

Requirements 2.5, 2.9, 3.7 and 1.10 (see the tasks block of 10.8).
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DISCOVER_PY = REPO_ROOT / "discovery" / "discover_brand.py"
DISCOVER_JS = REPO_ROOT / "discovery" / "discover_brand.js"
NODE = shutil.which("node")

# Runs a script as __main__ with Playwright made unimportable. A script that imports Playwright
# before its argument check fails with ImportError (exit 1), so exit 2 proves the import never ran.
RUNNER = (
    "import runpy, sys; "
    "sys.modules['playwright'] = None; sys.modules['playwright.async_api'] = None; "
    "sys.argv = sys.argv[1:]; "
    "runpy.run_path(sys.argv[0], run_name='__main__')"
)
BAD_ARGUMENTS = [
    [],
    ["ftp://example.org"],
    ["javascript:alert(1)"],
    ["example.org"],
    ["https://"],
    ["https://exa mple.org"],
    ["https://learn.example.org", "extra"],
]


def _default_logo() -> dict[str, str]:
    document = json.loads((REPO_ROOT / "config" / "branding" / "default.json").read_text(encoding="utf-8"))
    return {"file": document["fields"]["logo"]["file"], "alt": document["fields"]["logo_alt"]}


def _readme_header_image(text: str) -> str | None:
    """The first <img> tag above the first Markdown heading."""
    heading = re.search(r"^#", text, re.MULTILINE)
    header = text[: heading.start()] if heading else text
    match = re.search(r"<img\b[^>]*>", header, re.IGNORECASE)
    return match.group(0) if match else None


def _attribute(tag: str, name: str) -> str | None:
    match = re.search(rf'\b{name}\s*=\s*"([^"]*)"', tag, re.IGNORECASE)
    return html.unescape(match.group(1)) if match else None


# ----------------------------------------------------------------------- README header


def test_readme_header_image_matches_the_default_logo() -> None:
    tag = _readme_header_image((REPO_ROOT / "README.md").read_text(encoding="utf-8"))
    assert tag is not None, "README.md has no <img> above its first heading"
    logo = _default_logo()
    assert _attribute(tag, "src") == logo["file"]
    assert _attribute(tag, "alt") == logo["alt"]
    assert (REPO_ROOT / logo["file"]).is_file(), logo["file"]


# ----------------------------------------------------------------------- .dockerignore


def test_dockerignore_excludes_design_and_reincludes_only_the_luim_assets() -> None:
    lines = [line.strip() for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert "design/**" in lines
    assert "!design/luim/assets/**" in lines
    # The later negation must come after the exclusion to take effect.
    assert lines.index("!design/luim/assets/**") > lines.index("design/**")
    assert [line for line in lines if line.startswith("!design")] == ["!design/luim/assets/**"]


# ----------------------------------------------------------------------- discovery scripts


@pytest.mark.parametrize("arguments", BAD_ARGUMENTS, ids=lambda args: " ".join(args) or "no-argument")
def test_discover_brand_py_exits_2_without_importing_a_browser(arguments: list[str]) -> None:
    result = subprocess.run(
        [sys.executable, "-c", RUNNER, str(DISCOVER_PY), *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 2, result.stderr
    assert "usage:" in result.stderr
    assert result.stdout == ""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("arguments", BAD_ARGUMENTS, ids=lambda args: " ".join(args) or "no-argument")
def test_discover_brand_js_exits_2_without_loading_playwright(arguments: list[str]) -> None:
    result = subprocess.run(
        [NODE, str(DISCOVER_JS), *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 2, result.stderr
    assert "Cannot load" not in result.stderr


def test_discover_brand_py_writes_no_brand_or_program_file() -> None:
    """Req 2.5: the discovery script prints its data and writes no brand or program file."""
    source = DISCOVER_PY.read_text(encoding="utf-8")
    assert "brand.json" not in source
    assert "programs.json" not in source


# ----------------------------------------------------------------------- user-facing documents

USER_FACING_DOCS = (
    "README.md",
    "frontend/README.md",
    "DEPLOYMENT_GUIDE.md",
    "discovery/README.md",
    "assets/backgrounds/README.md",
)
BRAND_FOLDER = re.compile(r"assets[\\/]brand\b")
DESERT_DIAMOND_IMAGE = re.compile(r"desert[\s_-]*diamond", re.IGNORECASE)
LEGACY_NAME = re.compile(r"DDI-A[Ii]")  # case-sensitive, as Req 2.8 states
LEGACY_LITERAL = re.compile(r"desertdiamondinc|discovery[\s_-]*and[\s_-]*pursuit", re.IGNORECASE)


def test_user_facing_documents_reference_no_brand_folder_desert_diamond_image_or_legacy_name() -> None:
    """Req 1.6, 1.10: the user-facing documents name no assets/brand/ file, no Desert Diamond image and no legacy name."""
    problems: list[str] = []
    checks = (
        ("assets/brand/", BRAND_FOLDER),
        ("a Desert Diamond image", DESERT_DIAMOND_IMAGE),
        ("a legacy brand literal", LEGACY_LITERAL),
        ("the legacy DDI-Ai name", LEGACY_NAME),
    )
    for relative in USER_FACING_DOCS:
        path = REPO_ROOT / relative
        assert path.is_file(), f"{relative} is missing"
        text = path.read_text(encoding="utf-8")
        for label, pattern in checks:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"{relative}:{line} references {label}: {match.group(0)!r}")
    assert problems == []


# ----------------------------------------------------------------------- shipped frontend

CLOUDFLARE_CHALLENGE = "cdn-cgi/challenge-platform"
SHIPPED_FRONTEND = ("frontend/index.html", "frontend/src", "frontend/public")


def test_shipped_frontend_carries_no_cloudflare_challenge_reference() -> None:
    """Req 3.7: no page, script or source file of the frontend carries the injected challenge script."""
    hits: list[str] = []
    for relative in SHIPPED_FRONTEND:
        root = REPO_ROOT / relative
        if not root.exists():
            continue
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if CLOUDFLARE_CHALLENGE in text:
                hits.append(str(path.relative_to(REPO_ROOT)))
    assert hits == []
