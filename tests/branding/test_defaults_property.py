"""Task 2.4: property test for the Default_Branding loader (design Part A "Startup"; Req 3.5, 3.10).

- Property 43: Default_Branding loader rejects invalid files.

Each example writes a valid Default_Branding tree (the committed values with the test
``icon_owner``, a synthetic starfield Logo and a synthetic Brand_Mark) to a temporary directory,
applies exactly one mutation to the file or to one referenced image, and then checks:

- ``load_default_branding`` raises ``DefaultBrandingError`` naming the file (the Default_Branding
  file, or the image path as written in it), the first failing field, the check and the reason;
- ``python -m ddi_ai.branding.check_images`` (through ``check_images.run``) exits 1 and prints the
  same ``path: check: reason`` line for an image mutation, exits 2 when the file is missing, and
  exits 0 when the mutation does not touch an image.

The expected outcome of every mutation is decided by the generator, from what it changed. The
only oracle taken from the code under test is the Contrast_Pair computation (``contrast_check``),
which Property 11 covers on its own; this test pins which field the loader reports for it.

The example tests (real files, Req 3.2/3.3/3.4/3.8 values) are in ``test_defaults.py``; the CLI
examples are in ``test_check_images.py``.
"""

from __future__ import annotations

import copy
import io
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from PIL import Image

from ddi_ai.branding import assets
from ddi_ai.branding.check_images import EXIT_FAILED, EXIT_OK, EXIT_UNREADABLE, run
from ddi_ai.branding.defaults import (
    CHECK_CONTRAST,
    CHECK_DECODE,
    CHECK_DIMENSIONS,
    CHECK_EXISTS,
    CHECK_EXTENSION,
    CHECK_FIELD,
    CHECK_FORMAT,
    CHECK_FRAMES,
    CHECK_PATH,
    CHECK_READ,
    CHECK_REFERENCE,
    CHECK_SCHEMA,
    CHECK_SIZE,
    CHECK_TRAILING,
    TOP_LEVEL_KEYS,
    BrandingProblem,
    DefaultBrandingError,
    load_default_branding,
)
from ddi_ai.branding.fields import ASSET_FIELDS, THEME_TOKENS, VALUE_FIELDS
from ddi_ai.branding.pairs import contrast_check
from ddi_ai.branding.resolve import COLOUR_FIELD_ORDER, LOCKED_FIELDS, pair_fields
from ddi_ai.branding.validate import LEVEL_ORG
from tests.branding.strategies import UNKNOWN_NAMES, invalid_values
from tests.fixtures.branding.default_tree import (
    DEFAULT_FILE_REL,
    document_for_tests,
    write_default_branding_tree,
    write_document,
)
from tests.fixtures.branding.images import (
    KIND_TRUNCATED,
    animated_images,
    foreign_files,
    truncated_images,
    with_appended_payload,
)
from tests.fixtures.branding.logos import brand_mark, png_bytes, starfield_logo

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]

MAX_BYTES = assets.DEFAULT_MAX_BYTES  # 2,097,152 (Req 23.2)
MAX_PX = assets.DEFAULT_MAX_PX  # 4096 (Req 23.2)

# The valid starting point, built once. Its logo is a PNG: these properties check the PNG rules.
# The animated GIF logo has its own tests in test_default_logo_gif.py.
PNG_LOGO_FILE = "design/luim/assets/logo.png"
BASE_DOC: dict[str, Any] = document_for_tests()
BASE_DOC["fields"]["logo"] = {"file": PNG_LOGO_FILE}
LOGO_BYTES = png_bytes(starfield_logo())
MARK_BYTES = png_bytes(brand_mark())
IMAGE_FILES: dict[str, str] = {name: BASE_DOC["fields"][name]["file"] for name in ASSET_FIELDS}
DISTINCT_FILES: tuple[str, ...] = tuple(dict.fromkeys(IMAGE_FILES.values()))

NON_ASSET_FIELDS: tuple[str, ...] = tuple(name for name in VALUE_FIELDS if name not in ASSET_FIELDS)

UNKNOWN_FIELD_REASON = "unknown field (not in the Branding_Field registry)"
LOCKS_IN_FIELDS_REASON = "locked_fields belongs at the top level, beside fields"


def _first_field_for(file: str) -> str:
    """The first image field, in registry order, that names ``file``."""
    return next(name for name in ASSET_FIELDS if IMAGE_FILES[name] == file)


# --------------------------------------------------------------------------- #
# Mutations
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, repr=False)
class Mutation:
    """One change to a valid tree and what the loader and the CI check must report.

    ``document`` is the Default_Branding document to write (``None`` deletes the file);
    ``images`` lists image files to overwrite (``None`` deletes the file). ``image_path`` is the
    error path when the failure is about an image (as written in the file); otherwise the error
    names the Default_Branding file. ``reason`` is compared exactly, ``reason_prefix`` as a prefix.
    """

    label: str
    detail: str
    document: dict[str, Any] | None
    field: str | None
    check: str
    images: tuple[tuple[str, bytes | None], ...] = ()
    image_path: str | None = None
    reason: str | None = None
    reason_prefix: str | None = None
    reason_contains: tuple[str, ...] = ()
    cli_exit: int = EXIT_OK
    cli_line_prefix: str | None = None

    def __repr__(self) -> str:
        return (
            f"Mutation({self.label}: {self.detail}; expect field={self.field!r}, check={self.check!r}, "
            f"image_path={self.image_path!r}, cli_exit={self.cli_exit})"
        )


def _doc() -> dict[str, Any]:
    return copy.deepcopy(BASE_DOC)


def _short(value: Any, limit: int = 80) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


missing_file = st.just(
    Mutation(
        "file",
        "config/branding/default.json deleted",
        None,
        field=None,
        check=CHECK_READ,
        reason="file not found",
        cli_exit=EXIT_UNREADABLE,
    )
)


@st.composite
def schema_mutations(draw: st.DrawFn) -> Mutation:
    """A missing or unsupported ``schema_version``."""
    doc = _doc()
    if draw(st.booleans()):
        del doc["schema_version"]
        return Mutation("schema", "schema_version deleted", doc, "schema_version", CHECK_SCHEMA, reason="missing")
    bad = draw(
        st.one_of(
            st.integers(min_value=-(2**40), max_value=2**40).filter(lambda v: v != 1),
            st.sampled_from((1.0, 1.5, "1", "v1", True, False, None, [1], {"version": 1})),
        )
    )
    doc["schema_version"] = bad
    return Mutation(
        "schema",
        f"schema_version={_short(bad)}",
        doc,
        "schema_version",
        CHECK_SCHEMA,
        reason_prefix="unsupported schema version",
    )


@st.composite
def unknown_top_level_mutations(draw: st.DrawFn) -> Mutation:
    doc = _doc()
    key = draw(st.sampled_from(("website", "Fields", "schema", "locked", "version", "")))
    assert key not in TOP_LEVEL_KEYS
    doc[key] = draw(st.sampled_from(("x", 1, None, [], {})))
    return Mutation("top-level key", f"added {key!r}", doc, key, CHECK_SCHEMA, reason="unknown top-level key")


@st.composite
def unknown_field_mutations(draw: st.DrawFn) -> Mutation:
    doc = _doc()
    name = draw(st.sampled_from((*UNKNOWN_NAMES, LOCKED_FIELDS)))
    doc["fields"][name] = draw(st.sampled_from(("x", 1, None, [], {"file": IMAGE_FILES["logo"]})))
    reason = LOCKS_IN_FIELDS_REASON if name == LOCKED_FIELDS else UNKNOWN_FIELD_REASON
    return Mutation("unknown field", f"fields.{name!r} added", doc, name, CHECK_FIELD, reason=reason)


@st.composite
def missing_field_mutations(draw: st.DrawFn) -> Mutation:
    doc = _doc()
    name = draw(st.sampled_from((*VALUE_FIELDS, LOCKED_FIELDS)))
    if name == LOCKED_FIELDS:
        del doc[LOCKED_FIELDS]
        return Mutation("missing field", "locked_fields deleted", doc, name, CHECK_FIELD, reason_prefix="missing")
    del doc["fields"][name]
    if name in ASSET_FIELDS:
        # The CI check sees the missing image reference too.
        return Mutation(
            "missing field",
            f"fields.{name} deleted",
            doc,
            name,
            CHECK_FIELD,
            reason_prefix="missing",
            cli_exit=EXIT_FAILED,
            cli_line_prefix=f"{DEFAULT_FILE_REL}: {CHECK_REFERENCE}: fields.{name} is missing",
        )
    return Mutation("missing field", f"fields.{name} deleted", doc, name, CHECK_FIELD, reason_prefix="missing")


@st.composite
def null_field_mutations(draw: st.DrawFn) -> Mutation:
    doc = _doc()
    name = draw(st.sampled_from(VALUE_FIELDS))
    doc["fields"][name] = None
    if name in ASSET_FIELDS:
        reason = f"fields.{name} is null; it must name an image"
        return Mutation(
            "null field",
            f"fields.{name}=null",
            doc,
            name,
            CHECK_REFERENCE,
            reason=reason,
            cli_exit=EXIT_FAILED,
            cli_line_prefix=f"{DEFAULT_FILE_REL}: {CHECK_REFERENCE}: {reason}",
        )
    return Mutation("null field", f"fields.{name}=null", doc, name, CHECK_FIELD, reason="missing: null is not a value")


@st.composite
def bad_value_mutations(draw: st.DrawFn) -> Mutation:
    """A value that breaks one Req 21.1 rule (same generators as Property 5)."""
    doc = _doc()
    name = draw(st.sampled_from((*NON_ASSET_FIELDS, LOCKED_FIELDS)))
    value, rule = draw(invalid_values(name, LEVEL_ORG))
    if name == LOCKED_FIELDS:
        doc[LOCKED_FIELDS] = copy.deepcopy(value)
    else:
        doc["fields"][name] = copy.deepcopy(value)
    return Mutation(
        "bad value", f"{name}={_short(value)} breaks {rule}", doc, name, CHECK_FIELD, reason_prefix=f"{rule}: "
    )


@st.composite
def bad_reference_mutations(draw: st.DrawFn) -> Mutation:
    """An image field that does not hold ``{"file": "<path>"}``."""
    doc = _doc()
    name = draw(st.sampled_from(ASSET_FIELDS))
    file = IMAGE_FILES[name]
    value = draw(
        st.sampled_from((file, {"file": 3}, {"file": file, "alt": "x"}, {"path": file}, [file], {}, True, 7))
    )
    doc["fields"][name] = value
    prefix = f"fields.{name} must be"
    return Mutation(
        "bad reference",
        f"fields.{name}={_short(value)}",
        doc,
        name,
        CHECK_REFERENCE,
        reason_prefix=prefix,
        cli_exit=EXIT_FAILED,
        cli_line_prefix=f"{DEFAULT_FILE_REL}: {CHECK_REFERENCE}: {prefix}",
    )


# Image paths that break a path rule: (path, check). None of them can name a file inside the
# asset root, and the ones with ".." or an absolute form would point outside it.
BAD_PATHS: tuple[tuple[str, str], ...] = (
    ("../brand.png", CHECK_PATH),
    ("design/luim/assets/../../../../outside.png", CHECK_PATH),
    ("/srv/luim/logo.png", CHECK_PATH),
    ("C:/luim/logo.png", CHECK_PATH),
    ("design\\luim\\assets\\logo.png", CHECK_PATH),
    ("design/./luim/assets/logo.png", CHECK_PATH),
    ("design//luim/assets/logo.png", CHECK_PATH),
    ("design/luim/assets/", CHECK_PATH),
    ("", CHECK_PATH),
    ("design/luim/assets/logo\x00.png", CHECK_PATH),
    ("design/luim/assets/logo.svg", CHECK_EXTENSION),
    ("design/luim/assets/logo.gif", CHECK_EXTENSION),
    ("design/luim/assets/logo", CHECK_EXTENSION),
)


@st.composite
def bad_path_mutations(draw: st.DrawFn) -> Mutation:
    doc = _doc()
    name = draw(st.sampled_from(ASSET_FIELDS))
    # The logo field may be an animated GIF, so a .gif logo path is not a bad path there.
    choices = [(p, c) for p, c in BAD_PATHS if not (name == "logo" and p.endswith(".gif"))]
    path, check = draw(st.sampled_from(choices))
    doc["fields"][name] = {"file": path}
    return Mutation(
        "bad image path",
        f"fields.{name}.file={path!r}",
        doc,
        name,
        check,
        image_path=path,
        cli_exit=EXIT_FAILED,
    )


def _wide_png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (16, 21, 31)).save(buf, "PNG")
    return buf.getvalue()


@st.composite
def image_mutations(draw: st.DrawFn) -> Mutation:
    """One referenced image file deleted or replaced by bytes that fail ``inspect_image``."""
    file = draw(st.sampled_from(DISTINCT_FILES))
    field = _first_field_for(file)
    kind = draw(st.sampled_from(("missing", "size", "dimensions", "foreign", "truncated", "animated", "trailing")))
    reason: str | None = None
    data: bytes | None
    if kind == "missing":
        data, check, reason = None, CHECK_EXISTS, "file not found"
        detail = "deleted"
    elif kind == "size":
        base = LOGO_BYTES if file == IMAGE_FILES["logo"] else MARK_BYTES
        extra = draw(st.integers(min_value=1, max_value=4096))
        data = base + b"\x00" * (MAX_BYTES + extra - len(base))
        check, reason = CHECK_SIZE, f"{len(data)} bytes exceeds {MAX_BYTES} bytes"
        detail = f"{len(data)} bytes"
    elif kind == "dimensions":
        long_side = draw(st.integers(min_value=MAX_PX + 1, max_value=MAX_PX + 64))
        short_side = draw(st.integers(min_value=1, max_value=4))
        width, height = (long_side, short_side) if draw(st.booleans()) else (short_side, long_side)
        data = _wide_png(width, height)
        check, reason = CHECK_DIMENSIONS, f"{width}x{height} exceeds {MAX_PX} px"
        detail = f"{width}x{height} PNG"
    elif kind == "foreign":
        case = draw(foreign_files())
        data, check, detail = case.data, CHECK_FORMAT, repr(case)
    elif kind == "truncated":
        case = draw(truncated_images())
        assert case.kind == KIND_TRUNCATED
        # Cut inside the magic bytes the content names no format; otherwise it is incomplete.
        check = CHECK_FORMAT if case.format is None else CHECK_DECODE
        data, detail = case.data, repr(case)
    elif kind == "animated":
        case = draw(animated_images())
        data, check, detail = case.data, CHECK_FRAMES, repr(case)
    else:
        case = draw(with_appended_payload())
        data, check, detail = case.data, CHECK_TRAILING, repr(case)
    return Mutation(
        f"image {kind}",
        f"{file}: {detail}",
        _doc(),
        field,
        check,
        images=((file, data),),
        image_path=file,
        reason=reason,
        cli_exit=EXIT_FAILED,
    )


@st.composite
def contrast_mutations(draw: st.DrawFn) -> Mutation:
    """Well-formed colours that fail the Contrast_Check: one token or one topic tint copied."""
    doc = _doc()
    fields = doc["fields"]
    topics = fields["inspiration_topics"]
    if topics and draw(st.booleans()):
        index = draw(st.integers(min_value=0, max_value=len(topics) - 1))
        tint = fields["text"]
        topics[index]["tint"] = tint.upper() if draw(st.booleans()) else tint
        detail = f"inspiration_topics[{index}].tint = text"
    else:
        order = draw(st.permutations(THEME_TOKENS))
        target, source = order[0], order[1]
        value = fields[source]
        fields[target] = value.upper() if draw(st.booleans()) else value
        detail = f"{target} = {source}"
    tokens = {name: fields[name].lower() for name in THEME_TOKENS}
    tints = [{**topic, "tint": topic["tint"].lower()} for topic in topics]
    failures = contrast_check(tokens, tints)
    assume(failures)
    first = failures[0]
    # A failing pair is reported against the first colour field it is computed from.
    field = next(name for name in COLOUR_FIELD_ORDER if name in pair_fields(first))
    return Mutation(
        "contrast",
        detail,
        doc,
        field,
        CHECK_CONTRAST,
        reason_contains=(first.foreground, first.background, first.foreground_colour, first.background_colour,
                         f"needs {first.required:g}:1"),
    )


def mutations() -> st.SearchStrategy[Mutation]:
    return st.one_of(
        missing_file,
        schema_mutations(),
        unknown_top_level_mutations(),
        unknown_field_mutations(),
        missing_field_mutations(),
        null_field_mutations(),
        bad_value_mutations(),
        bad_reference_mutations(),
        bad_path_mutations(),
        image_mutations(),
        contrast_mutations(),
    )


# --------------------------------------------------------------------------- #
# Applying a mutation and running the CI check
# --------------------------------------------------------------------------- #


def _apply(mutation: Mutation, root: Path) -> Path:
    """Write a valid tree under ``root``, apply ``mutation``; returns the Default_Branding file."""
    tree = write_default_branding_tree(root, document=BASE_DOC, logo=LOGO_BYTES, mark=MARK_BYTES)
    if mutation.document is None:
        tree.default_file.unlink()
    else:
        write_document(tree.default_file, mutation.document)
    for rel, data in mutation.images:
        target = root / rel
        if data is None:
            target.unlink()
        else:
            target.write_bytes(data)
    return tree.default_file


def _check_images(root: Path) -> tuple[int, list[str], str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(DEFAULT_FILE_REL, ".", max_bytes=MAX_BYTES, max_px=MAX_PX, out=out, err=err, base=root)
    return code, out.getvalue().splitlines(), err.getvalue()


# --------------------------------------------------------------------------- #
# Property 43
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 43: Default_Branding loader rejects invalid files
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(mutation=mutations())
def test_property_43_default_branding_loader_rejects_invalid_files(mutation: Mutation) -> None:
    """**Validates: Requirements 3.5, 3.10**"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        default_file = _apply(mutation, root)

        with pytest.raises(DefaultBrandingError) as info:
            load_default_branding(default_file, root)
        err = info.value

        # The file, the first failing field, the check and the reason.
        expected_path = mutation.image_path if mutation.image_path is not None else str(default_file)
        assert (err.path, err.field, err.check) == (expected_path, mutation.field, mutation.check)
        assert err.reason
        if mutation.reason is not None:
            assert err.reason == mutation.reason
        if mutation.reason_prefix is not None:
            assert err.reason.startswith(mutation.reason_prefix), err.reason
        for part in mutation.reason_contains:
            assert part in err.reason, (part, err.reason)

        # The first problem is the error's own, and the message leads with it (Req 3.5 log line).
        first = err.problems[0]
        assert first == BrandingProblem(err.path, err.field, err.check, err.reason)
        assert str(err).startswith(f"Default_Branding invalid: {first.describe()}")
        assert err.path in str(err) and err.reason in str(err)
        if err.field:
            assert f"(field {err.field})" in str(err)

        # The CI check (Req 3.10): the same image path and failed check, exit 1.
        code, lines, errors = _check_images(root)
        assert code == mutation.cli_exit, (code, lines, errors)
        if mutation.image_path is not None:
            assert f"{err.path}: {err.check}: {err.reason}" in lines, lines
        if mutation.cli_line_prefix is not None:
            assert any(line.startswith(mutation.cli_line_prefix) for line in lines), lines
        if code == EXIT_UNREADABLE:
            assert errors.startswith(f"{DEFAULT_FILE_REL}: {CHECK_READ}: file not found"), errors
        if code == EXIT_OK:
            assert lines and lines[-1].startswith("Default_Branding images OK"), lines
