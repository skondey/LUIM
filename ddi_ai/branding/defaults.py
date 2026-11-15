"""Default_Branding loader (design Part A "Startup", Data Models; Req 3.1, 3.5, 3.9, 3.10).

:func:`load_default_branding` reads ``config/branding/default.json`` (schema version 1), checks
every value against the field registry (``fields.py``) with the same value checks as a
submission (``validate.check_value``), checks every referenced image with
``assets.inspect_image``, runs the Contrast_Check on the Theme_Tokens and Inspiration_Topic
tints, and computes the Default Logo's representative colour and opaque flag once (Part C,
decision ac). It returns a :class:`DefaultBranding` or raises :class:`DefaultBrandingError`.

The error names the file, the first failing field and the reason, for example::

    Default_Branding invalid: design/luim/assets/logo.png (field logo): file not found
    Default_Branding invalid: config/branding/default.json (field icon_owner): too_short: ...

For an image the reported path is the image path as written in the file (relative to the asset
root); for anything else it is the Default_Branding file. Every problem found is kept on
:attr:`DefaultBrandingError.problems`, so the log can list all of them; the first one is the
error's own ``path``, ``field`` and ``reason``.

Order of checks, which defines "first":

1. The file: readable, at most 1 MiB, UTF-8 without a byte order mark, valid JSON without
   duplicate keys, a JSON object. Failures stop here (field ``None``).
2. Top-level keys: only ``schema_version``, ``fields`` and ``locked_fields``. A missing or
   unsupported ``schema_version`` stops here; so does a ``fields`` value that is not an object.
3. Unknown names in ``fields``, in file order (the loader rejects any key not in the registry).
4. Every Branding_Field in registry order: present, not ``null``, and valid. Image fields hold
   ``{"file": "<path>"}``; the path is relative, uses ``/``, has no ``..``, ``.`` or empty
   segment, ends in ``.png``, ``.jpg``, ``.jpeg`` or ``.webp``, resolves inside the asset root
   (symbolic links included), exists and passes ``inspect_image``.
5. ``locked_fields``: a duplicate-free list of user-overridable fields.
6. The Contrast_Check, only when every colour field passed step 4. A failing pair is reported
   against the first colour field it is computed from.

Image path rules and checks are shared with the CI check (``check_images.py``) through
:func:`check_image_reference` and :func:`image_problems`, so startup and CI report the same path
and check name (``path: check: reason``).

:func:`load_configured_default_branding` is what startup calls: it takes the ``branding``
config section, resolves relative paths against the repository root (``/app`` in images) via
:func:`configured_paths`, and passes the Allowed_Font_List, the Allowed_Icon_Set and the
Brand_Asset limits. The test suite points :func:`configured_paths` at a generated tree
(``tests/conftest.py``), so tests never read the real Logo.

Everything here is file-only and opens no network connection.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Any

from PIL import Image

from ddi_ai.branding import assets
from ddi_ai.branding.fields import ASSET_FIELDS, FIELDS, THEME_TOKENS, VALUE_FIELDS
from ddi_ai.branding.pairs import PairResult, contrast_check
from ddi_ai.branding.resolve import COLOUR_FIELD_ORDER, LOCKED_FIELDS, pair_fields
from ddi_ai.branding.text import has_control_chars
from ddi_ai.branding.validate import LEVEL_ORG, ValidationContext, ValueProblem, check_value

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO_ROOT / "config" / "branding" / "default.json"
DEFAULT_ICON_SET_FILE = REPO_ROOT / "config" / "branding" / "icon_set.json"

SCHEMA_VERSION = 1
TOP_LEVEL_KEYS: tuple[str, ...] = ("schema_version", "fields", LOCKED_FIELDS)
IMAGE_KEY = "file"
IMAGE_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp")
# Animated GIF: the Default_Branding logo only (assets.inspect_default_logo_gif).
GIF_EXTENSION = ".gif"
LOGO_FIELD = "logo"
MAX_FILE_BYTES = 1_048_576  # default.json is a few KiB; anything near this is not a branding file

ICON_SET_VERSION = 1

# Check names in ``path: check: reason`` lines and on errors.
CHECK_READ = "read"
CHECK_SCHEMA = "schema"
CHECK_FIELD = "field"
CHECK_REFERENCE = "reference"
CHECK_PATH = "path"
CHECK_EXTENSION = "extension"
CHECK_ASSET_ROOT = "asset_root"
CHECK_EXISTS = "exists"
CHECK_SIZE = "size"
CHECK_FORMAT = "format"
CHECK_DECODE = "decode"
CHECK_DIMENSIONS = "dimensions"
CHECK_FRAMES = "frames"
CHECK_TRAILING = "trailing_data"
CHECK_CONTRAST = "contrast"

# inspect_image reason code -> check name.
REJECTION_CHECKS: Mapping[str, str] = MappingProxyType(
    {
        assets.REASON_TOO_LARGE: CHECK_SIZE,
        assets.REASON_FORMAT: CHECK_FORMAT,
        assets.REASON_CORRUPT: CHECK_DECODE,
        assets.REASON_DIMENSIONS: CHECK_DIMENSIONS,
        assets.REASON_ANIMATED: CHECK_FRAMES,
        assets.REASON_FRAMES: CHECK_FRAMES,
        assets.REASON_PIXELS: CHECK_DIMENSIONS,
        assets.REASON_TRAILING: CHECK_TRAILING,
    }
)

# Extra guidance for fields the operator has to fill in.
_HINTS: Mapping[str, str] = MappingProxyType(
    {
        "icon_owner": (
            "set fields.icon_owner to the name of the Menu_Icon owner (1-80 characters, "
            "Open Question 1)"
        ),
    }
)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class BrandingProblem:
    """One failed check: the file it concerns, the field (``None`` for the whole file) and why."""

    path: str
    field: str | None
    check: str
    reason: str

    def describe(self) -> str:
        where = f"{self.path} (field {self.field})" if self.field else self.path
        return f"{where}: {self.reason}"

    def line(self) -> str:
        """The ``path: check: reason`` form printed by ``check_images``."""
        return f"{self.path}: {self.check}: {self.reason}"


class DefaultBrandingError(RuntimeError):
    """The Default_Branding cannot be used. Startup refuses to continue (Req 3.5).

    ``path``, ``field`` and ``reason`` describe the first failing check; ``problems`` holds every
    problem found, the first one included.
    """

    def __init__(
        self,
        path: str | Path,
        field: str | None,
        reason: str,
        *,
        check: str | None = None,
        problems: Iterable[BrandingProblem] = (),
    ) -> None:
        self.path = str(path)
        self.field = field
        self.reason = reason
        self.check = check
        first = BrandingProblem(self.path, field, check or CHECK_FIELD, reason)
        listed = tuple(problems)
        self.problems: tuple[BrandingProblem, ...] = listed if listed else (first,)
        message = f"Default_Branding invalid: {first.describe()}"
        more = self.problems[1:]
        if more:
            message += f"; {len(more)} more: " + "; ".join(p.describe() for p in more)
        super().__init__(message)

    @classmethod
    def from_problems(cls, problems: Iterable[BrandingProblem]) -> DefaultBrandingError:
        listed = tuple(problems)
        if not listed:
            raise ValueError("at least one problem is needed")
        first = listed[0]
        return cls(first.path, first.field, first.reason, check=first.check, problems=listed)


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class DefaultImage:
    """A checked Default_Branding image."""

    field: str
    file: str  # as written in default.json, relative to the asset root
    path: Path  # resolved absolute path
    facts: assets.ImageFacts
    sha256: str


@dataclass(frozen=True, slots=True)
class DefaultBranding:
    """A loaded, valid Default_Branding.

    ``fields`` holds every value field, normalised (NFC text, lower-case colours); image fields
    keep their ``{"file": ...}`` shape. Use :meth:`values` for the mapping that
    ``resolve.resolve_org`` and ``resolve.resolve_effective`` take.
    """

    path: Path
    asset_root: Path
    schema_version: int
    fields: Mapping[str, Any]
    locked_fields: tuple[str, ...]
    images: Mapping[str, DefaultImage]
    logo_rep_color: str
    logo_opaque: bool
    default_version: str  # SHA-256 (hex) of the file bytes

    def values(self) -> dict[str, Any]:
        """A deep copy of every value field plus ``locked_fields``, for the resolve functions."""
        out = copy.deepcopy(dict(self.fields))
        out[LOCKED_FIELDS] = list(self.locked_fields)
        return out

    def value(self, name: str) -> Any:
        """A copy of one Default_Branding value."""
        if name == LOCKED_FIELDS:
            return list(self.locked_fields)
        return copy.deepcopy(self.fields[name])

    def image_path(self, name: str) -> Path:
        """Absolute path of the image behind ``logo``, ``brand_mark`` or ``hero_art``."""
        return self.images[name].path


def default_version_of(data: bytes) -> str:
    """``default_version`` of the effective endpoint: SHA-256 (hex) of the file bytes."""
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- #
# Reading the file
# --------------------------------------------------------------------------- #


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _read_error(path: str | Path, reason: str) -> DefaultBrandingError:
    return DefaultBrandingError(path, None, reason, check=CHECK_READ)


def read_document(path: str | Path) -> tuple[dict[str, Any], bytes]:
    """The decoded JSON object and the raw bytes. Raises :class:`DefaultBrandingError` (check ``read``)."""
    file = Path(path)
    try:
        with file.open("rb") as fp:
            data = fp.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        raise _read_error(path, "file not found") from None
    except IsADirectoryError:
        raise _read_error(path, "is a directory, not a file") from None
    except OSError as exc:
        raise _read_error(path, f"cannot be read ({type(exc).__name__})") from None
    if len(data) > MAX_FILE_BYTES:
        raise _read_error(path, f"larger than {MAX_FILE_BYTES} bytes")
    if data.startswith(b"\xef\xbb\xbf"):
        raise _read_error(path, "starts with a UTF-8 byte order mark; save it as UTF-8 without BOM")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _read_error(path, f"not UTF-8 text (byte {exc.start})") from None
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise _read_error(path, f"not valid JSON (line {exc.lineno}, column {exc.colno}): {exc.msg}") from None
    except ValueError as exc:  # duplicate key
        raise _read_error(path, f"not valid JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise _read_error(path, "the top level must be a JSON object")
    return doc, data


def document_fields(doc: Mapping[str, Any], path: str | Path) -> Mapping[str, Any]:
    """``doc["fields"]`` when it is an object; else :class:`DefaultBrandingError` (check ``schema``)."""
    if "fields" not in doc:
        raise DefaultBrandingError(path, "fields", "missing", check=CHECK_SCHEMA)
    fields = doc["fields"]
    if not isinstance(fields, dict):
        raise DefaultBrandingError(path, "fields", "must be a JSON object", check=CHECK_SCHEMA)
    return fields


# --------------------------------------------------------------------------- #
# Images (shared with check_images)
# --------------------------------------------------------------------------- #


def image_path_problem(file: object, *, allow_gif: bool = False) -> tuple[str, str] | None:
    """``(check, reason)`` when ``file`` breaks a path rule, else ``None``. Pure.

    ``allow_gif`` is set only for the Default_Branding logo, the one field that may be an animated GIF.
    """
    if not isinstance(file, str) or file == "":
        return CHECK_PATH, "must be a non-empty relative path"
    if has_control_chars(file):
        return CHECK_PATH, "must not contain control characters"
    if "\\" in file:
        return CHECK_PATH, "must use / as the separator"
    win = PureWindowsPath(file)
    if file.startswith("/") or win.drive or win.root or PurePosixPath(file).is_absolute():
        return CHECK_PATH, "must be relative to the asset root, not absolute"
    parts = file.split("/")
    if ".." in parts:
        return CHECK_PATH, "must not contain .."
    if any(part in ("", ".") for part in parts):
        return CHECK_PATH, "must not contain empty or . segments"
    extensions = (*IMAGE_EXTENSIONS, GIF_EXTENSION) if allow_gif else IMAGE_EXTENSIONS
    if not file.lower().endswith(extensions):
        return CHECK_EXTENSION, "must end in " + ", ".join(extensions)
    return None


def _dimensions_text(data: bytes) -> str | None:
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
    except Exception:  # header unreadable or a decompression-bomb refusal
        return None
    return f"{width}x{height}"


def _rejection_problem(
    field: str,
    file: str,
    rejection: assets.AssetRejection,
    data: bytes,
    size: int,
    max_bytes: int,
    max_px: int,
    *,
    gif_allowed: bool = False,
) -> BrandingProblem:
    check = REJECTION_CHECKS.get(rejection.reason, CHECK_DECODE)
    if rejection.reason in (assets.REASON_FRAMES, assets.REASON_PIXELS):
        return BrandingProblem(file, field, check, rejection.message)
    if check == CHECK_SIZE:
        reason = f"{size} bytes exceeds {max_bytes} bytes"
    elif check == CHECK_FORMAT:
        kinds = "PNG, JPEG, WebP or GIF" if gif_allowed else "PNG, JPEG or WebP"
        reason = f"not a {kinds} image (checked by content, not by name)"
    elif check == CHECK_DIMENSIONS:
        dims = _dimensions_text(data)
        reason = f"{dims} exceeds {max_px} px" if dims else f"exceeds {max_px} px"
    elif check == CHECK_FRAMES:
        reason = "has more than one frame (animated images are not allowed)"
    elif check == CHECK_TRAILING:
        reason = "has data after the end of the image"
    else:
        reason = "could not be decoded as a complete image (corrupt or truncated)"
    return BrandingProblem(file, field, check, reason)


def _inspect_file(
    field: str,
    file: str,
    asset_root: Path,
    max_bytes: int,
    max_px: int,
    logo_gif: assets.DefaultLogoLimits | None = None,
) -> tuple[DefaultImage, bytes] | BrandingProblem:
    """Path rules, existence and the image checks for one Default_Branding image.

    ``logo_gif`` (the ``branding.default_logo_*`` limits) makes an animated GIF acceptable, for the
    logo field only. Any other field naming a ``.gif`` file gets the extension problem.
    """
    gif = logo_gif if field == LOGO_FIELD else None
    rule = image_path_problem(file, allow_gif=gif is not None)
    if rule is not None:
        return BrandingProblem(str(file), field, *rule)
    root = asset_root.resolve()
    target = (root / file).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return BrandingProblem(file, field, CHECK_PATH, "resolves outside the asset root")
    if not target.exists():
        return BrandingProblem(file, field, CHECK_EXISTS, "file not found")
    if not target.is_file():
        return BrandingProblem(file, field, CHECK_EXISTS, "not a regular file")
    animated = gif if gif is not None and file.lower().endswith(GIF_EXTENSION) else None
    cap = animated.max_bytes if animated is not None else max_bytes
    try:
        size = target.stat().st_size
        with target.open("rb") as fp:
            data = assets.read_capped(fp, cap)
    except OSError as exc:
        return BrandingProblem(file, field, CHECK_EXISTS, f"cannot be read ({type(exc).__name__})")
    if animated is not None:
        result = assets.inspect_default_logo_gif(data, animated, max_px=max_px)
    else:
        result = assets.inspect_image(data, max_bytes=max_bytes, max_px=max_px)
    if isinstance(result, assets.AssetRejection):
        return _rejection_problem(field, file, result, data, size, cap, max_px, gif_allowed=gif is not None)
    image = DefaultImage(field, file, target, result, hashlib.sha256(data).hexdigest())
    return image, data


def check_image_file(
    field: str,
    file: str,
    asset_root: str | Path,
    *,
    max_bytes: int = assets.DEFAULT_MAX_BYTES,
    max_px: int = assets.DEFAULT_MAX_PX,
    logo_gif: assets.DefaultLogoLimits | None = None,
) -> DefaultImage | BrandingProblem:
    """Path rules, existence and ``inspect_image`` for one image file."""
    result = _inspect_file(field, file, Path(asset_root), max_bytes, max_px, logo_gif)
    return result if isinstance(result, BrandingProblem) else result[0]


def _reference_file(field: str, value: object, default_path: str) -> str | BrandingProblem:
    if value is None:
        return BrandingProblem(default_path, field, CHECK_REFERENCE, f"fields.{field} is null; it must name an image")
    if not isinstance(value, Mapping) or set(value) != {IMAGE_KEY} or not isinstance(value[IMAGE_KEY], str):
        return BrandingProblem(
            default_path, field, CHECK_REFERENCE, f'fields.{field} must be {{"{IMAGE_KEY}": "<path>"}}'
        )
    return value[IMAGE_KEY]


def check_image_reference(
    field: str,
    value: object,
    asset_root: str | Path,
    *,
    default_path: str | Path = "config/branding/default.json",
    max_bytes: int = assets.DEFAULT_MAX_BYTES,
    max_px: int = assets.DEFAULT_MAX_PX,
) -> DefaultImage | BrandingProblem:
    """Check an image field value (``{"file": "<path>"}``) and the file it names."""
    file = _reference_file(field, value, str(default_path))
    if isinstance(file, BrandingProblem):
        return file
    return check_image_file(field, file, asset_root, max_bytes=max_bytes, max_px=max_px)


def asset_root_problem(asset_root: str | Path) -> BrandingProblem | None:
    root = Path(asset_root)
    if not root.is_dir():
        return BrandingProblem(str(asset_root), None, CHECK_ASSET_ROOT, "asset root is not a directory")
    return None


def image_problems(
    fields: Mapping[str, Any],
    asset_root: str | Path,
    *,
    default_path: str | Path = "config/branding/default.json",
    max_bytes: int = assets.DEFAULT_MAX_BYTES,
    max_px: int = assets.DEFAULT_MAX_PX,
    logo_gif: assets.DefaultLogoLimits | None = assets.DefaultLogoLimits(),
) -> list[BrandingProblem]:
    """Every image problem of a Default_Branding ``fields`` object (the CI check, Req 3.10).

    A missing image field is a ``reference`` problem on the Default_Branding file. Each file is
    checked once even when several fields name it; each field still gets its own problem.
    """
    root_problem = asset_root_problem(asset_root)
    if root_problem is not None:
        return [root_problem]
    problems: list[BrandingProblem] = []
    seen: dict[str, DefaultImage | BrandingProblem] = {}
    for name in ASSET_FIELDS:
        if name not in fields:
            problems.append(BrandingProblem(str(default_path), name, CHECK_REFERENCE, f"fields.{name} is missing"))
            continue
        file = _reference_file(name, fields[name], str(default_path))
        if isinstance(file, BrandingProblem):
            problems.append(file)
            continue
        if file not in seen:
            seen[file] = check_image_file(
                name, file, asset_root, max_bytes=max_bytes, max_px=max_px, logo_gif=logo_gif
            )
        result = seen[file]
        if isinstance(result, BrandingProblem):
            problems.append(BrandingProblem(result.path, name, result.check, result.reason))
    return problems


# --------------------------------------------------------------------------- #
# Icon set
# --------------------------------------------------------------------------- #


def load_icon_glyphs(path: str | Path = DEFAULT_ICON_SET_FILE) -> tuple[str, ...]:
    """The Allowed_Icon_Set glyphs of ``icon_set.json``; :class:`DefaultBrandingError` when unusable."""
    doc, _data = read_document(path)
    if doc.get("version") != ICON_SET_VERSION or isinstance(doc.get("version"), bool):
        raise DefaultBrandingError(path, "version", f"must be {ICON_SET_VERSION}", check=CHECK_SCHEMA)
    glyphs = doc.get("glyphs")
    if (
        not isinstance(glyphs, list)
        or not glyphs
        or not all(isinstance(g, str) and g != "" and not has_control_chars(g) for g in glyphs)
        or len(set(glyphs)) != len(glyphs)
    ):
        raise DefaultBrandingError(path, "glyphs", "must be a non-empty list of distinct glyphs", check=CHECK_SCHEMA)
    return tuple(glyphs)


# --------------------------------------------------------------------------- #
# Loader
# --------------------------------------------------------------------------- #


def _default_allowed_fonts() -> tuple[str, ...]:
    from ddi_ai.config.schema import BrandingSection

    return tuple(BrandingSection().allowed_fonts)


def _field_reason(name: str, problem: ValueProblem) -> str:
    reason = f"{problem.rule}: {problem.message}"
    hint = _HINTS.get(name)
    return f"{reason} ({hint})" if hint else reason


def _contrast_reason(result: PairResult) -> str:
    return (
        f"{result.foreground} {result.foreground_colour} on {result.background} {result.background_colour} "
        f"is {result.ratio_2dp:.2f}:1, needs {result.required:g}:1"
    )


def _contrast_field(result: PairResult) -> str:
    names = pair_fields(result)
    return next(name for name in COLOUR_FIELD_ORDER if name in names)


def _logo_facts(data: bytes) -> tuple[str, bool]:
    with Image.open(io.BytesIO(data)) as img:
        img.load()
        return assets.logo_facts(img)


def load_default_branding(
    path: str | Path,
    asset_root: str | Path,
    *,
    allowed_fonts: Collection[str] | None = None,
    allowed_glyphs: Collection[str] | None = None,
    max_bytes: int = assets.DEFAULT_MAX_BYTES,
    max_px: int = assets.DEFAULT_MAX_PX,
    logo_gif: assets.DefaultLogoLimits | None = assets.DefaultLogoLimits(),
) -> DefaultBranding:
    """Load and check the Default_Branding file at ``path``; images resolve against ``asset_root``.

    ``allowed_fonts`` defaults to the schema default Allowed_Font_List and ``allowed_glyphs`` to
    the repository ``icon_set.json``. ``logo_gif`` sets the limits for an animated GIF logo (None
    refuses GIF). Raises :class:`DefaultBrandingError`.
    """
    shown = str(path)
    doc, data = read_document(path)
    fonts = tuple(allowed_fonts) if allowed_fonts is not None else _default_allowed_fonts()
    glyphs = tuple(allowed_glyphs) if allowed_glyphs is not None else load_icon_glyphs()

    # Step 2: top level.
    for key in doc:
        if key not in TOP_LEVEL_KEYS:
            raise DefaultBrandingError(shown, key, "unknown top-level key", check=CHECK_SCHEMA)
    if "schema_version" not in doc:
        raise DefaultBrandingError(shown, "schema_version", "missing", check=CHECK_SCHEMA)
    version = doc["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        raise DefaultBrandingError(
            shown,
            "schema_version",
            f"unsupported schema version {json.dumps(version)} (supported: {SCHEMA_VERSION})",
            check=CHECK_SCHEMA,
        )
    raw = document_fields(doc, shown)
    root_problem = asset_root_problem(asset_root)
    if root_problem is not None:
        raise DefaultBrandingError.from_problems([root_problem])

    problems: list[BrandingProblem] = []

    # Step 3: unknown names.
    for name in raw:
        if name not in VALUE_FIELDS:
            reason = (
                "locked_fields belongs at the top level, beside fields"
                if name == LOCKED_FIELDS
                else "unknown field (not in the Branding_Field registry)"
            )
            problems.append(BrandingProblem(shown, name, CHECK_FIELD, reason))

    # Step 4: every value field, registry order.
    ctx = ValidationContext(default={}, allowed_fonts=fonts, allowed_glyphs=glyphs)
    values: dict[str, Any] = {}
    images: dict[str, DefaultImage] = {}
    image_bytes: dict[str, bytes] = {}
    root = Path(asset_root)
    for name in VALUE_FIELDS:
        if name not in raw:
            problems.append(BrandingProblem(shown, name, CHECK_FIELD, "missing: every Branding_Field needs a value"))
            continue
        value = raw[name]
        if name in ASSET_FIELDS:
            file = _reference_file(name, value, shown)
            if isinstance(file, BrandingProblem):
                problems.append(file)
                continue
            result = _inspect_file(name, file, root, max_bytes, max_px, logo_gif)
            if isinstance(result, BrandingProblem):
                problems.append(result)
                continue
            images[name], image_bytes[name] = result
            values[name] = {IMAGE_KEY: file}
            continue
        if value is None:
            problems.append(BrandingProblem(shown, name, CHECK_FIELD, "missing: null is not a value"))
            continue
        try:
            values[name] = check_value(name, value, LEVEL_ORG, ctx)
        except ValueProblem as problem:
            problems.append(BrandingProblem(shown, name, CHECK_FIELD, _field_reason(name, problem)))

    # Step 5: locks.
    locks: tuple[str, ...] = ()
    if LOCKED_FIELDS not in doc:
        problems.append(BrandingProblem(shown, LOCKED_FIELDS, CHECK_FIELD, "missing: use [] for no locks"))
    else:
        try:
            locks = tuple(check_value(LOCKED_FIELDS, doc[LOCKED_FIELDS], LEVEL_ORG, ctx))
        except ValueProblem as problem:
            problems.append(BrandingProblem(shown, LOCKED_FIELDS, CHECK_FIELD, _field_reason(LOCKED_FIELDS, problem)))

    # Step 6: Contrast_Check, when every colour field is usable.
    if all(name in values for name in COLOUR_FIELD_ORDER):
        tokens = {name: values[name] for name in THEME_TOKENS}
        for failure in contrast_check(tokens, values["inspiration_topics"]):
            problems.append(BrandingProblem(shown, _contrast_field(failure), CHECK_CONTRAST, _contrast_reason(failure)))

    if problems:
        raise DefaultBrandingError.from_problems(problems)

    try:
        rep, opaque = _logo_facts(image_bytes["logo"])
    except Exception as exc:  # pragma: no cover - inspect_image already decoded it
        raise DefaultBrandingError(
            images["logo"].file, "logo", f"representative colour failed ({type(exc).__name__})", check=CHECK_DECODE
        ) from None

    ordered = {name: values[name] for name in VALUE_FIELDS}
    if set(ordered) != set(FIELDS) - {LOCKED_FIELDS}:  # pragma: no cover - registry invariant
        raise RuntimeError("Default_Branding values do not cover the field registry")
    return DefaultBranding(
        path=Path(path),
        asset_root=root,
        schema_version=version,
        fields=MappingProxyType(ordered),
        locked_fields=locks,
        images=MappingProxyType(images),
        logo_rep_color=rep,
        logo_opaque=opaque,
        default_version=default_version_of(data),
    )


# --------------------------------------------------------------------------- #
# Configured loading (startup)
# --------------------------------------------------------------------------- #


def resolve_repo_path(value: str | Path, base: Path = REPO_ROOT) -> Path:
    """``value`` as is when absolute, else relative to ``base`` (the repository root)."""
    path = Path(value)
    return path if path.is_absolute() else base / path


def _section(config_or_section: Any) -> Any:
    return getattr(config_or_section, "branding", config_or_section)


def configured_paths(config_or_section: Any) -> tuple[Path, Path]:
    """``(default_file, asset_root)`` of the ``branding`` config section, resolved.

    ``tests/conftest.py`` replaces this function to point every test at a generated tree.
    """
    section = _section(config_or_section)
    return resolve_repo_path(section.default_file), resolve_repo_path(section.asset_root)


def configured_logo_limits(config_or_section: Any) -> assets.DefaultLogoLimits:
    """The ``branding.default_logo_*`` limits of the config section (animated GIF logo)."""
    section = _section(config_or_section)
    return assets.DefaultLogoLimits(
        max_bytes=section.default_logo_max_bytes,
        max_frames=section.default_logo_max_frames,
        max_pixels=section.default_logo_max_pixels,
    )


def load_configured_default_branding(config_or_section: Any) -> DefaultBranding:
    """What ``create_app()`` and worker start call: the Default_Branding named by the config."""
    section = _section(config_or_section)
    default_file, asset_root = configured_paths(section)
    glyphs = load_icon_glyphs(resolve_repo_path(section.icon_set_file))
    return load_default_branding(
        default_file,
        asset_root,
        allowed_fonts=tuple(section.allowed_fonts),
        allowed_glyphs=glyphs,
        max_bytes=section.asset_max_bytes,
        max_px=section.asset_max_px,
        logo_gif=configured_logo_limits(section),
    )


__all__ = [
    "CHECK_ASSET_ROOT",
    "CHECK_CONTRAST",
    "CHECK_DECODE",
    "CHECK_DIMENSIONS",
    "CHECK_EXISTS",
    "CHECK_EXTENSION",
    "CHECK_FIELD",
    "CHECK_FORMAT",
    "CHECK_FRAMES",
    "CHECK_PATH",
    "CHECK_READ",
    "CHECK_REFERENCE",
    "CHECK_SCHEMA",
    "CHECK_SIZE",
    "CHECK_TRAILING",
    "DEFAULT_FILE",
    "DEFAULT_ICON_SET_FILE",
    "IMAGE_EXTENSIONS",
    "REJECTION_CHECKS",
    "REPO_ROOT",
    "SCHEMA_VERSION",
    "BrandingProblem",
    "DefaultBranding",
    "DefaultBrandingError",
    "DefaultImage",
    "asset_root_problem",
    "check_image_file",
    "check_image_reference",
    "configured_logo_limits",
    "configured_paths",
    "default_version_of",
    "document_fields",
    "image_path_problem",
    "image_problems",
    "load_configured_default_branding",
    "load_default_branding",
    "load_icon_glyphs",
    "read_document",
    "resolve_repo_path",
]
