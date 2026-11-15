"""Render_Branding_Snapshot: the branding a run renders with (design Part G; Req 27.1-27.13, 32.4).

A run records its snapshot once, before it is first saved (:func:`capture_render_snapshot`). The
snapshot holds the Org-resolved render fields (never a User_Branding_Override), the Logo and
Brand_Mark files with their variants under ``runs/<run_id>/branding/``, the sampled ``logo_colors``
and the QA notes of the capture. Later phases build the run's Brand_Kit and FontSet from it:

- :func:`kit_for_run` returns an in-memory ``BrandKit`` (name, tagline, colours, subject themes,
  logo variants).
- :func:`fontset_for` resolves the heading and body families to the TTF files the dashboard serves.
- :func:`default_render_snapshot` is what a run without a stored snapshot renders with (Req 32.4).
  It is computed on each load and never stored.

Snapshot file references are storage keys relative to the file storage root (``location`` "run")
or paths relative to the repository root (``location`` "kit", the committed Brand_Kit files). The
Brand_Kit returned by :func:`kit_for_run` holds absolute paths, which are never stored.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import io
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from PIL import Image
from sqlalchemy.exc import SQLAlchemyError

from ddi_ai.brand.kit import (
    DEFAULT_THEME,
    LOGO_VARIANTS,
    BrandColors,
    BrandFonts,
    BrandKit,
    FontSpec,
    LogoColors,
    LogoVariant,
    SubjectTheme,
    load_brand_kit,
)
from ddi_ai.brand.logo_variants import derive_variants, use_on
from ddi_ai.brand.prepare_logos import sample_logo_colors
from ddi_ai.branding.assets import (
    LOGO_EXTENSIONS,
    AssetRejection,
    first_frame,
    inspect_image,
    parse_asset_id,
    sniff_logo_format,
)
from ddi_ai.branding.defaults import DefaultBranding, load_configured_default_branding
from ddi_ai.branding.fonts import FontManifest, FontManifestError, default_manifest, load_font_manifest
from ddi_ai.branding.resolve import RENDER_FIELDS, ResolvedField, render_fields
from ddi_ai.branding.store import BrandingStore, BrandingStoreError
from ddi_ai.branding.validate import ASSET_REF_KEY
from ddi_ai.config.loader import load_config
from ddi_ai.models.run import GenerationRun
from ddi_ai.storage.files import FileStorage, LocalFileStorage, StorageError, get_storage
from ddi_ai.video_pipeline.slides import FONTS_DIR, FontSet, find_fonts

logger = logging.getLogger(__name__)

SNAPSHOT_SCHEMA_VERSION = 1
RUN_BRANDING_DIR = "runs/{run_id}/branding"
SOURCE_ORG = "org"
SOURCE_DEFAULT = "default"
LOCATION_RUN = "run"  # file key relative to the file storage root
LOCATION_KIT = "kit"  # path relative to the repository root (the committed Brand_Kit files)
IMAGE_FIELDS = ("logo", "brand_mark")
# Theme_Tokens and text fields of the snapshot, in Req 27.1 order (images are listed separately).
VALUE_FIELDS: tuple[str, ...] = tuple(name for name in RENDER_FIELDS if name not in IMAGE_FIELDS)
# Default_Branding families for a run whose snapshot font is unusable (Req 27.12); they match the
# font_heading and font_body values of config/branding/default.json.
DEFAULT_HEADING_FAMILY = "Manrope"
DEFAULT_BODY_FAMILY = "DM Sans"

SourceJob = Callable[[BrandingStore, FileStorage], Awaitable[Any]]


class RenderSnapshotError(RuntimeError):
    """The snapshot cannot be recorded: Org_Branding, the Default_Branding or file storage fails."""


# --------------------------------------------------------------------------- #
# Sources
# --------------------------------------------------------------------------- #


async def run_configured_source(job: SourceJob) -> Any:
    """Run ``job`` with the configured Org_Branding store and file storage.

    The store is built on its own engine with NullPool, as the branding worker does, because
    each capture runs its own event loop. ``tests/conftest.py`` replaces this function with an
    in-memory source so that tests never need the database.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.branding.store import SqlBrandingStore
    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url

    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        return await job(SqlBrandingStore(maker), get_storage())
    finally:
        await engine.dispose()


def _local_storage_root() -> Path:
    storage = get_storage()
    if not isinstance(storage, LocalFileStorage):
        raise StorageError("render branding needs local file storage to locate run files")
    return storage.root


# --------------------------------------------------------------------------- #
# Capture (Req 27.1, 27.11)
# --------------------------------------------------------------------------- #


def capture_render_snapshot(run_id: UUID | str, config: Any | None = None) -> dict[str, Any]:
    """Record the Render_Branding_Snapshot of a run that is starting (Req 27.1).

    Call once per run, before the run is first saved. ``config`` (an ``AppConfig``) names the
    Default_Branding; None loads the configuration. Raises :class:`RenderSnapshotError` when
    Org_Branding or file storage cannot be read or written. An Org image that cannot be read falls
    back to the Default_Branding image of the same field and adds a QA note (Req 27.11).
    """
    default = load_configured_default_branding(config if config is not None else load_config())

    async def job(store: BrandingStore, storage: FileStorage) -> dict[str, Any]:
        return await capture_with_store(run_id, store=store, storage=storage, default=default)

    try:
        return asyncio.run(run_configured_source(job))
    except (BrandingStoreError, StorageError, OSError, SQLAlchemyError) as exc:
        raise RenderSnapshotError(f"the run's branding cannot be recorded ({type(exc).__name__})") from exc


async def capture_with_store(
    run_id: UUID | str,
    *,
    store: BrandingStore,
    storage: FileStorage,
    default: DefaultBranding,
) -> dict[str, Any]:
    """The capture itself, with the store and storage given. Returns the snapshot as a JSON-safe dict."""
    folder = RUN_BRANDING_DIR.format(run_id=str(UUID(str(run_id))))
    org = (await store.org()).as_org()
    resolved = render_fields(default.values(), org)
    notes: list[str] = []

    logo = await _resolve_image("logo", resolved["logo"], default, store, storage, notes)
    brand_mark = await _resolve_image("brand_mark", resolved["brand_mark"], default, store, storage, notes)

    sampled = sample_logo_colors(logo.pixels)
    if sampled is None:
        kit_colours = load_brand_kit().logo_colors
        gold, blue = kit_colours.gold, kit_colours.blue
        colour_note: str | None = "not sampled: the Logo has no warm and cool colour; the committed Brand_Kit colours are used"
        sampled_flag = False
    else:
        gold, blue = sampled
        colour_note = None
        sampled_flag = True

    snapshot: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        **{name: resolved[name].value for name in VALUE_FIELDS},
        "logo": _store_image_variants(storage, folder, "logo", logo, blue),
        "brand_mark": _store_image_variants(storage, folder, "brand_mark", brand_mark, blue),
        "logo_colors": {"gold": gold, "blue": blue, "sampled": sampled_flag, "note": colour_note},
        "notes": notes,
    }
    return snapshot


@dataclass(frozen=True, slots=True)
class _Image:
    source: str
    data: bytes  # the file as stored: a GIF logo keeps its animation here
    pixels: Image.Image  # the first frame, RGBA (the colour sample and the variants come from it)


async def _resolve_image(
    name: str,
    resolved: ResolvedField,
    default: DefaultBranding,
    store: BrandingStore,
    storage: FileStorage,
    notes: list[str],
) -> _Image:
    """The Org image when it can be read, else the Default_Branding image of the same field."""
    if resolved.source == SOURCE_ORG:
        org_image = await _readable_org_image(store, storage, resolved.value)
        if org_image is not None:
            return org_image
        notes.append(f"{name}: the Org_Branding image cannot be read; the Default_Branding {name} is used for this run")
    try:
        data = default.image_path(name).read_bytes()
        pixels = first_frame(data)
    except Exception as exc:  # the loader checked these files; a failure here is a broken install
        raise RenderSnapshotError(f"the Default_Branding {name} image cannot be read") from exc
    return _Image(SOURCE_DEFAULT, data, pixels)


async def _readable_org_image(
    store: BrandingStore, storage: FileStorage, value: Any
) -> _Image | None:
    asset_id = parse_asset_id(value.get(ASSET_REF_KEY)) if isinstance(value, Mapping) else None
    if asset_id is None:
        return None
    record = await store.asset(asset_id)
    if record is None:
        return None
    try:
        data = storage.read_bytes(record.storage_key)
    except (OSError, StorageError):
        return None
    if isinstance(inspect_image(data), AssetRejection):
        return None
    try:
        pixels = first_frame(data)
    except Exception:  # Pillow raises several types for corrupt data
        return None
    return _Image(SOURCE_ORG, data, pixels)


def _png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _store_image_variants(
    storage: FileStorage, folder: str, name: str, image: _Image, logo_blue: str
) -> dict[str, Any]:
    """Write the full-colour copy and the derived black and white variants (Req 3.6, 27.1).

    The full-colour copy holds the stored bytes, so a GIF logo keeps its animation. The variants
    are derived from the first frame, the same frame the Brand_Kit and the colour sample use.
    """
    fmt = sniff_logo_format(image.data)
    if fmt is None:
        raise RenderSnapshotError(f"the {name} image is not PNG, JPEG, WebP or GIF")
    variants = derive_variants(image.pixels)
    entries: dict[str, Any] = {}
    for variant_name in LOGO_VARIANTS:
        variant = variants[variant_name]
        if variant_name == "full_color":
            key, payload = f"{folder}/{name}.{LOGO_EXTENSIONS[fmt]}", image.data
        else:
            key, payload = f"{folder}/{name}_{variant_name}.png", _png_bytes(variant.image)
        stored_key = storage.save(key, payload)
        entries[variant_name] = {
            "file": stored_key,
            "status": variant.status,
            "plated": variant.plated,
            "use_on": use_on(variant, logo_blue),
            "note": variant.note,
        }
    return {"source": image.source, "location": LOCATION_RUN, "variants": entries}


# --------------------------------------------------------------------------- #
# Default snapshot (Req 32.4)
# --------------------------------------------------------------------------- #


def default_render_snapshot(
    default: DefaultBranding | None = None, *, base_kit: BrandKit | None = None
) -> dict[str, Any]:
    """The snapshot of the Default_Branding, for runs created before migration 0012 (Req 32.4).

    Nothing is stored for it. The Logo and Brand_Mark variants are the committed Brand_Kit files
    (location "kit"), so ``python -m ddi_ai.branding.build_kit`` must have run for them to match the
    Default_Branding images.
    """
    default_branding = default if default is not None else load_configured_default_branding(load_config())
    kit = base_kit if base_kit is not None else load_brand_kit()
    values = default_branding.fields
    colours = kit.logo_colors
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        **{name: copy.deepcopy(values[name]) for name in VALUE_FIELDS},
        "logo": _kit_image_entry(kit, "prepared"),
        "brand_mark": _kit_image_entry(kit, "mark"),
        "logo_colors": {"gold": colours.gold, "blue": colours.blue, "sampled": colours.sampled, "note": colours.note},
        "notes": [],
    }


def _kit_image_entry(kit: BrandKit, attr: str) -> dict[str, Any]:
    variants: dict[str, Any] = {}
    for name in LOGO_VARIANTS:
        logo = kit.logos[name]
        variants[name] = {
            "file": getattr(logo, attr),
            "status": logo.status,
            "plated": logo.plated,
            "use_on": logo.use_on,
            "note": logo.note,
        }
    return {"source": SOURCE_DEFAULT, "location": LOCATION_KIT, "variants": variants}


# --------------------------------------------------------------------------- #
# Run Brand_Kit (Req 27.2-27.7, 27.13)
# --------------------------------------------------------------------------- #


def kit_for_run(run: GenerationRun, base_kit: BrandKit, *, storage_root: Path | None = None) -> BrandKit:
    """The Brand_Kit a run renders with: its snapshot, else the Default_Branding for a pre-migration run."""
    snapshot = run.render_branding_snapshot
    if snapshot is None:
        snapshot = default_render_snapshot(base_kit=base_kit)
    return kit_from_snapshot(snapshot, base_kit, storage_root=storage_root)


def kit_from_snapshot(
    snapshot: Mapping[str, Any], base_kit: BrandKit, *, storage_root: Path | None = None
) -> BrandKit:
    """Build the in-memory Brand_Kit for ``snapshot``.

    ``base_kit`` supplies the subject theme palettes kept when ``use_subject_themes`` is on.
    ``storage_root`` is the file storage root, used for ``location`` "run" files; None uses the
    configured local storage.
    """
    root = storage_root if storage_root is not None else _local_storage_root()

    def path_of(entry: Mapping[str, Any], file: str | None) -> str | None:
        if file is None:
            return None
        base = root if entry["location"] == LOCATION_RUN else base_kit.root
        return str(base.joinpath(*file.split("/")))

    bg, text = snapshot["background"], snapshot["text"]
    accent, accent_2 = snapshot["accent"], snapshot["accent_2"]
    colors = BrandColors(primary=bg, accent=accent, background=text, text=bg, text_on_dark=text)

    base_default = base_kit.subject_themes[DEFAULT_THEME]
    run_default = SubjectTheme(
        name=DEFAULT_THEME,
        label="Site default",
        accent=accent,
        accent_2=accent_2,
        background_dark=bg,
        background_light=text,
        default_background="dark",
        logo_preference=list(base_default.logo_preference),
    )
    if snapshot["use_subject_themes"]:
        themes = {key: theme.model_copy() for key, theme in base_kit.subject_themes.items()}
        themes[DEFAULT_THEME] = run_default
    else:
        themes = {key: run_default.model_copy(update={"name": key}) for key in base_kit.subject_themes}

    logo_set = _readable_image_entry(snapshot["logo"], "logo", "prepared", base_kit, root)
    mark_set = _readable_image_entry(snapshot["brand_mark"], "brand_mark", "mark", base_kit, root)
    logos: dict[str, LogoVariant] = {}
    for name in LOGO_VARIANTS:
        logo_entry = logo_set["variants"][name]
        mark_entry = mark_set["variants"][name]
        logos[name] = LogoVariant(
            source=f"{logo_set['source']} logo",
            prepared=path_of(logo_set, logo_entry["file"]) or "",
            mark=path_of(mark_set, mark_entry["file"]),
            use_on=logo_entry["use_on"],
            status=logo_entry["status"],
            note=logo_entry["note"],
            plated=logo_entry["plated"],
        )

    manifest = _manifest_or_none(FONTS_DIR)
    fonts = BrandFonts(
        headings=_font_spec(snapshot["font_heading"], manifest),
        body=_font_spec(snapshot["font_body"], manifest),
    )
    colours = snapshot["logo_colors"]
    kit = BrandKit(
        schema_version=base_kit.schema_version,
        name=snapshot["product_name"],
        tagline=snapshot["tagline"],
        website="",
        colors=colors,
        logo_colors=LogoColors(**{k: colours[k] for k in ("gold", "blue", "sampled", "note")}),
        fonts=fonts,
        logos=logos,
        subject_themes=themes,
    )
    kit._root = base_kit.root
    return kit


def _readable_image_entry(
    entry: Mapping[str, Any], field: str, attr: str, base_kit: BrandKit, root: Path
) -> Mapping[str, Any]:
    """``entry`` when each file it names can be read, else the Default_Branding image of the field (Req 27.11)."""
    if entry["location"] == LOCATION_KIT:
        return entry
    for variant in entry["variants"].values():
        path = root.joinpath(*variant["file"].split("/"))
        if not (path.is_file() and os.access(path, os.R_OK)):
            logger.warning(
                "render branding: the run's %s file %s cannot be read; the Default_Branding %s is drawn",
                field,
                variant["file"],
                field,
            )
            return _kit_image_entry(base_kit, attr)
    return entry


def _font_spec(family: str, manifest: FontManifest | None) -> FontSpec:
    if manifest is not None and family in manifest.families:
        fallback = ", ".join(manifest.fallback_stack(family)[1:])
    else:
        fallback = "sans-serif"
    return FontSpec(family=family, fallback=fallback, source="Allowed_Font_List")


# --------------------------------------------------------------------------- #
# Run FontSet (Req 27.10, 27.12)
# --------------------------------------------------------------------------- #


def fontset_for(snapshot: Mapping[str, Any], *, fonts_dir: str | Path | None = None) -> FontSet:
    """The heading and body fonts of a snapshot, as the dashboard serves them (Req 27.10, 27.12).

    A system family, a family missing from the manifest or an unreadable file uses the
    Default_Branding family of the same role and adds a warning to the returned FontSet.
    """
    directory = Path(fonts_dir) if fonts_dir is not None else FONTS_DIR
    manifest = _manifest_or_none(directory)
    notes: list[str] = []
    heading = _usable_family(manifest, snapshot["font_heading"], DEFAULT_HEADING_FAMILY, "heading", notes)
    body = _usable_family(manifest, snapshot["font_body"], DEFAULT_BODY_FAMILY, "body", notes)
    fonts = find_fonts(directory, heading_family=heading, body_family=body)
    return dataclasses.replace(fonts, warnings=[*fonts.warnings, *notes])


def _usable_family(
    manifest: FontManifest | None, family: str, default_family: str, role: str, notes: list[str]
) -> str:
    if manifest is not None and manifest.font_file(family) is not None:
        return family
    if manifest is None or family not in manifest.families:
        reason = "is not in the font manifest"
    elif manifest.families[family].system:
        reason = "is a system font"
    else:
        reason = "has a font file that cannot be read"
    notes.append(f"{role} font {family} {reason}; this run uses the Default_Branding {role} font {default_family}")
    return default_family


def _manifest_or_none(directory: Path) -> FontManifest | None:
    try:
        if directory == FONTS_DIR:
            return default_manifest()
        return load_font_manifest(directory / "fonts.json")
    except FontManifestError:
        return None


__all__ = [
    "RenderSnapshotError",
    "SNAPSHOT_SCHEMA_VERSION",
    "capture_render_snapshot",
    "capture_with_store",
    "default_render_snapshot",
    "fontset_for",
    "kit_for_run",
    "kit_from_snapshot",
    "run_configured_source",
]
