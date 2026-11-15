"""CI check of the Default_Branding images (design Part A and Part H; Req 3.10).

    python -m ddi_ai.branding.check_images [--file config/branding/default.json] [--asset-root .]

Runs the image part of the Default_Branding loader (``defaults.image_problems``: path rules,
existence and ``assets.inspect_image``) on every image that ``default.json`` references, and
prints one ``path: check: reason`` line per failure on standard output, for example::

    design/luim/assets/logo.png: exists: file not found
    design/luim/assets/logo.png: dimensions: 5120x2880 exceeds 4096 px

Exit status: 0 when every image passes, 1 when any image check fails, 2 when ``default.json``
cannot be read (missing, unreadable, not JSON, or without a ``fields`` object); the exit-2
message goes to standard error in the same ``path: check: reason`` form.

Only the images are checked here. The other Default_Branding values are checked by the loader
at startup and by the test suite. Relative paths resolve against the repository root, like the
``branding`` config defaults. The size and dimension limits default to the schema defaults
(``branding.asset_max_bytes``, ``branding.asset_max_px``), so the check needs no secrets or
environment.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from ddi_ai.branding import assets
from ddi_ai.branding.defaults import (
    CHECK_READ,
    CHECK_SCHEMA,
    DefaultBrandingError,
    configured_logo_limits,
    document_fields,
    image_problems,
    read_document,
    resolve_repo_path,
)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNREADABLE = 2


def _section() -> Any:
    from ddi_ai.config.schema import BrandingSection

    return BrandingSection()


def run(
    default_file: str,
    asset_root: str,
    *,
    max_bytes: int,
    max_px: int,
    out: TextIO,
    err: TextIO,
    base: Path | None = None,
    logo_gif: assets.DefaultLogoLimits | None = assets.DefaultLogoLimits(),
) -> int:
    """Check the images of ``default_file``; returns the exit status. Paths print as given.

    ``logo_gif`` are the limits for an animated GIF logo; ``None`` refuses GIF.
    """
    resolve = (lambda p: resolve_repo_path(p, base)) if base is not None else resolve_repo_path
    path = resolve(default_file)
    try:
        doc, _data = read_document(path)
        fields = document_fields(doc, default_file)
    except DefaultBrandingError as exc:
        check = exc.check if exc.check in (CHECK_READ, CHECK_SCHEMA) else CHECK_READ
        detail = f"fields: {exc.reason}" if exc.field == "fields" else exc.reason
        print(f"{default_file}: {check}: {detail}", file=err)
        return EXIT_UNREADABLE

    problems = image_problems(
        fields,
        resolve(asset_root),
        default_path=default_file,
        max_bytes=max_bytes,
        max_px=max_px,
        logo_gif=logo_gif,
    )
    lines: list[str] = []
    for problem in problems:
        line = problem.line()
        if line not in lines:
            lines.append(line)
    for line in lines:
        print(line, file=out)
    if lines:
        print(f"Default_Branding image check failed: {len(lines)} problem(s) in {default_file}", file=err)
        return EXIT_FAILED
    print(f"Default_Branding images OK ({default_file})", file=out)
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    section = _section()
    default_file, asset_root = section.default_file, section.asset_root
    max_bytes, max_px = section.asset_max_bytes, section.asset_max_px
    parser = argparse.ArgumentParser(
        prog="python -m ddi_ai.branding.check_images",
        description="Check every image the Default_Branding file references (Req 3.10).",
    )
    parser.add_argument("--file", default=default_file, help=f"Default_Branding file (default: {default_file})")
    parser.add_argument(
        "--asset-root", default=asset_root, help=f"directory image paths resolve against (default: {asset_root})"
    )
    parser.add_argument("--max-bytes", type=int, default=max_bytes, help=f"size limit (default: {max_bytes})")
    parser.add_argument("--max-px", type=int, default=max_px, help=f"width and height limit (default: {max_px})")
    args = parser.parse_args(argv)
    if args.max_bytes < 1 or args.max_px < 1:
        parser.error("--max-bytes and --max-px must be positive")
    return run(
        args.file,
        args.asset_root,
        max_bytes=args.max_bytes,
        max_px=args.max_px,
        out=sys.stdout,
        err=sys.stderr,
        logo_gif=configured_logo_limits(section),
    )


if __name__ == "__main__":
    sys.exit(main())
