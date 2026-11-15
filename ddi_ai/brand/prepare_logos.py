"""Prepare the LUIM logo files for compositing (needs Pillow).

    python -m ddi_ai.brand.prepare_logos [--kit discovery/brand_kit.json] [--root .]

For each logo in ``brand_kit.json`` ``logos`` (full_color, black, white):

* Opens the source (filenames may contain spaces) and converts to RGBA.
* If the file already has real transparency, its alpha is kept.
* Otherwise the opaque background (sampled from the corners) is keyed out with a
  soft edge: alpha grows linearly with the color distance from the background.
* The white (reversed) logo is only accepted if it can genuinely be separated:
  white-on-white without alpha is reported **unusable** (never faked).
* Trims to the content bounding box + 4% padding and saves
  ``assets/brand/logo_<variant>.png`` plus ``logo_<variant>_mark.png`` (the
  diamond mark above the largest empty-row gap) when such a gap exists.
* Samples the gold/blue of the full-color logo and writes them back to
  ``logo_colors`` with ``"sampled": true``.
* Derived white logo: when the white source is unusable, or the kit's white
  entry has ``"derive_from": "black"``, and the black logo is ready, the white
  logo (and mark) is derived from the prepared black logo by setting every RGB
  value to white while keeping the alpha channel exactly. The entry is marked
  ``"status": "derived"`` and ``"review": "pending"`` (the user must review it).

``--preview`` also writes ``assets/brand/preview.png`` (1200x700): full_color
on #f4f7fc, black on #ffffff and white on navy #081a45, side by side.

Idempotent: re-running overwrites the same outputs. Exits 1 only when a source
file is missing or unreadable.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat, UnidentifiedImageError

from ddi_ai.brand.kit import DEFAULT_KIT_PATH, REPO_ROOT

VARIANTS = ("full_color", "black", "white")

ALPHA_REAL = 250  # any alpha below this means the file has real transparency
KEY_LO = 12  # distance to background <= this -> fully transparent
KEY_HI = 60  # distance >= this -> fully opaque (linear ramp in between)
CONTENT_ALPHA = 8  # alpha above this counts as visible content
PAD_FRACTION = 0.04
NEAR_WHITE_MIN = 230  # every channel >= this -> near white
MIN_GAP_FRACTION = 0.01  # mark/wordmark gap must be >= 1% of the logo height
MIN_MARK_FRACTION = 0.10  # mark must be >= 10% of the logo height
DERIVED_MIN_LUMINANCE = 250  # derived white logo: mean visible luminance floor
DERIVED_NOTE = (
    "white version derived from the black logo by recoloring (shape unchanged); "
    "pending user review"
)
_DERIVED_KEYS = ("derived_from", "derived_source", "original_source", "original_source_note", "review")

PREVIEW_SIZE = (1200, 700)
PREVIEW_PANELS = (("full_color", "#f4f7fc"), ("black", "#ffffff"), ("white", "#081a45"))

_ALPHA_LUT = [
    0 if v <= KEY_LO else 255 if v >= KEY_HI else round((v - KEY_LO) * 255 / (KEY_HI - KEY_LO))
    for v in range(256)
]
_MASK_LUT = [255 if v > CONTENT_ALPHA else 0 for v in range(256)]


@dataclass
class PrepResult:
    variant: str
    source: Path
    status: str  # "ready" | "unusable" | "error" | "derived"
    output: Path | None = None
    mark: Path | None = None
    size: tuple[int, int] | None = None
    notes: list[str] = field(default_factory=list)


def _hex(rgb: tuple[int, ...]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb[:3])


def _near_white(rgb: tuple[int, ...]) -> bool:
    return min(rgb[:3]) >= NEAR_WHITE_MIN


def has_real_alpha(img: Image.Image) -> bool:
    lo, _hi = img.getchannel("A").getextrema()
    return lo < ALPHA_REAL


def background_color(img: Image.Image) -> tuple[int, int, int]:
    """Mean of the four corner pixels (logos sit on a uniform canvas)."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    corners = [rgb.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    return tuple(round(sum(c[i] for c in corners) / 4) for i in range(3))  # type: ignore[return-value]


def distance_map(img: Image.Image, bg: tuple[int, int, int]) -> Image.Image:
    """Per-pixel max channel distance from ``bg`` (mode L)."""
    rgb = img.convert("RGB")
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, bg))
    r, g, b = diff.split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b)


def key_out(img: Image.Image, bg: tuple[int, int, int]) -> Image.Image:
    """Make pixels close to ``bg`` transparent, with a soft edge."""
    out = img.convert("RGBA")
    out.putalpha(distance_map(out, bg).point(_ALPHA_LUT))
    return out


def content_mask(img: Image.Image) -> Image.Image:
    return img.getchannel("A").point(_MASK_LUT)


def crop_to_content(img: Image.Image) -> Image.Image | None:
    bbox = content_mask(img).getbbox()
    return img.crop(bbox) if bbox else None


def pad(img: Image.Image, fraction: float = PAD_FRACTION) -> Image.Image:
    p = max(1, round(fraction * max(img.size)))
    canvas = Image.new("RGBA", (img.width + 2 * p, img.height + 2 * p), (255, 255, 255, 0))
    canvas.paste(img, (p, p))
    return canvas


def find_mark_split(img: Image.Image) -> int | None:
    """Row where the largest empty-row gap starts (mark is above it), or None."""
    mask = content_mask(img)
    w, h = mask.size
    data = mask.tobytes()
    occupied = [data[y * w : (y + 1) * w].count(0) != w for y in range(h)]
    best: tuple[int, int] | None = None  # (length, start)
    y = 0
    while y < h:
        if occupied[y]:
            y += 1
            continue
        start = y
        while y < h and not occupied[y]:
            y += 1
        if start > 0 and y < h:  # interior gap only
            if best is None or (y - start) > best[0]:
                best = (y - start, start)
    if best is None:
        return None
    length, start = best
    if length < max(2, MIN_GAP_FRACTION * h) or start < MIN_MARK_FRACTION * h:
        return None
    return start


def _remove(path: Path | None) -> None:
    if path is not None:
        path.unlink(missing_ok=True)


def prepare_logo(
    source: Path, dest: Path, variant: str, mark_dest: Path | None = None
) -> PrepResult:
    """Prepare one logo file. Never raises for bad images; see ``status``."""
    result = PrepResult(variant=variant, source=source, status="error")
    try:
        with Image.open(source) as im:
            im.load()
            rgba = im.convert("RGBA")
    except (FileNotFoundError, UnidentifiedImageError, OSError) as exc:
        result.notes.append(f"unreadable: {exc}")
        return result

    def unusable(reason: str) -> PrepResult:
        result.status = "unusable"
        result.notes.append(reason)
        _remove(dest)  # never leave a stale file that looks usable
        _remove(mark_dest)
        return result

    if has_real_alpha(rgba):
        keyed = rgba
        result.notes.append("source has transparency; alpha kept")
    else:
        bg = background_color(rgba)
        max_dist = distance_map(rgba, bg).getextrema()[1]
        if max_dist <= KEY_LO:
            if variant == "white" and _near_white(bg):
                return unusable(
                    "white-on-white with no alpha channel: the logo cannot be separated "
                    "from its background; supply a PNG with transparency or a white logo "
                    "on a dark background"
                )
            return unusable(f"no content distinguishable from the background {_hex(bg)}")
        if variant == "white" and _near_white(bg):
            return unusable(
                "opaque white background with non-white content: this is not a "
                "reversed (white) logo"
            )
        if variant != "white" and not _near_white(bg):
            result.notes.append(f"background {_hex(bg)} is not white; keyed out anyway")
        keyed = key_out(rgba, bg)
        result.notes.append(f"opaque background {_hex(bg)} made transparent (soft edge)")

    crop = crop_to_content(keyed)
    if crop is None:
        return unusable("no visible content after removing the background")

    if variant == "white":
        r, g, b = ImageStat.Stat(crop.convert("RGB"), content_mask(crop)).mean[:3]
        if 0.2126 * r + 0.7152 * g + 0.0722 * b < 128:
            return unusable(
                f"visible content is dark (mean {_hex((round(r), round(g), round(b)))}); "
                "not a reversed (white) logo"
            )

    dest.parent.mkdir(parents=True, exist_ok=True)
    out = pad(crop)
    out.save(dest, "PNG")
    result.status, result.output, result.size = "ready", dest, out.size

    if mark_dest is not None:
        split = find_mark_split(crop)
        mark = crop_to_content(crop.crop((0, 0, crop.width, split))) if split else None
        if mark is None:
            _remove(mark_dest)
            result.notes.append("no clear gap between mark and wordmark; mark crop skipped")
        else:
            pad(mark).save(mark_dest, "PNG")
            result.mark = mark_dest
    return result


def recolor_white(img: Image.Image) -> Image.Image:
    """Same shape: RGB of every pixel set to white, alpha channel kept exactly."""
    rgba = img.convert("RGBA")
    out = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    out.putalpha(rgba.getchannel("A"))
    return out


def verify_derived(original: Image.Image, derived: Image.Image) -> str | None:
    """None if ``derived`` is a valid white recolor of ``original``, else the reason."""
    a_orig, a_der = original.convert("RGBA").getchannel("A"), derived.getchannel("A")
    if a_orig.getbbox() != a_der.getbbox() or a_orig.tobytes() != a_der.tobytes():
        return "alpha channel differs from the black logo"
    mask = content_mask(derived)
    if mask.getbbox() is None:
        return "no visible content"
    r, g, b = ImageStat.Stat(derived.convert("RGB"), mask).mean[:3]
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if lum < DERIVED_MIN_LUMINANCE:
        return f"visible content luminance {lum:.0f} < {DERIVED_MIN_LUMINANCE}"
    return None


def derive_white(
    black_logo: Path, dest: Path, black_mark: Path | None = None, mark_dest: Path | None = None
) -> PrepResult:
    """Derive the white logo (and mark) from the prepared black logo.

    Files are only written after verification passes; on failure the result is
    ``unusable`` and nothing is written.
    """
    result = PrepResult(variant="white", source=black_logo, status="unusable")
    try:
        with Image.open(black_logo) as im:
            im.load()
            black = im.convert("RGBA")
    except (FileNotFoundError, UnidentifiedImageError, OSError) as exc:
        result.notes.append(f"derive failed, black logo unreadable: {exc}")
        return result
    white = recolor_white(black)
    problem = verify_derived(black, white)
    if problem:
        result.notes.append(f"derive failed: {problem}")
        return result

    white_mark = None
    if black_mark is not None and mark_dest is not None and black_mark.is_file():
        with Image.open(black_mark) as im:
            im.load()
            bm = im.convert("RGBA")
        white_mark = recolor_white(bm)
        if verify_derived(bm, white_mark):
            white_mark = None

    dest.parent.mkdir(parents=True, exist_ok=True)
    white.save(dest, "PNG")
    result.status, result.output, result.size = "derived", dest, white.size
    result.notes.append(DERIVED_NOTE)
    if white_mark is not None:
        white_mark.save(mark_dest, "PNG")
        result.mark = mark_dest
    else:
        _remove(mark_dest)
    return result


def _original_source_note(source: str, notes: list[str]) -> str:
    label = Path(source).stem.rsplit(" ", 1)[-1]  # "brand logo3" -> "logo3"
    joined = "; ".join(notes)
    if "visible content is dark" in joined:
        return f"{label} contains dark content, not a reversed logo"
    return f"{label}: {joined}" if joined else label


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


UNAVAILABLE_STATUSES = ("unusable", "missing", "error")


def render_preview(logos: Mapping[str, Mapping[str, Any]], images: Mapping[str, Image.Image]) -> Image.Image:
    """The 1200x700 preview canvas (RGBA).

    ``logos`` maps each variant to its kit entry (``status`` and optional ``review``).
    ``images`` maps a variant to its prepared RGBA logo; a variant without an image is drawn as
    "not available".
    """
    width, height = PREVIEW_SIZE
    panel_w = width // len(PREVIEW_PANELS)
    label_h, pad_px = 70, 40
    canvas = Image.new("RGBA", PREVIEW_SIZE, (255, 255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    font = _font(26)

    for i, (variant, bg) in enumerate(PREVIEW_PANELS):
        x0 = i * panel_w
        draw.rectangle((x0, 0, x0 + panel_w - 1, height - 1), fill=bg)
        dark_bg = sum(int(bg[j : j + 2], 16) for j in (1, 3, 5)) < 3 * 128
        ink = "#ffffff" if dark_bg else "#0f172a"
        entry = logos.get(variant) or {}
        status = entry.get("status", "missing")
        label = variant if status == "ready" else f"{variant} ({status})"
        if entry.get("review"):
            label = f"{variant} ({status}, review {entry['review']})"
        draw.text((x0 + pad_px // 2, height - label_h + 20), label, fill=ink, font=font)

        box_w, box_h = panel_w - 2 * pad_px, height - label_h - 2 * pad_px
        logo = images.get(variant)
        if logo is None:
            draw.text((x0 + pad_px, pad_px + box_h // 2), "not available", fill=ink, font=font)
            continue
        scale = min(box_w / logo.width, box_h / logo.height)
        size = (max(1, round(logo.width * scale)), max(1, round(logo.height * scale)))
        logo = logo.resize(size, Image.LANCZOS)
        pos = (x0 + pad_px + (box_w - size[0]) // 2, pad_px + (box_h - size[1]) // 2)
        canvas.alpha_composite(logo, pos)
    return canvas


def make_preview(kit_path: Path, root: Path, dest: Path | None = None) -> Path:
    """Write a 1200x700 side-by-side preview of the three logo variants."""
    data = json.loads(kit_path.read_text(encoding="utf-8"))
    logos = data.get("logos", {})
    images: dict[str, Image.Image] = {}
    for variant, entry in logos.items():
        if not entry.get("prepared") or entry.get("status", "missing") in UNAVAILABLE_STATUSES:
            continue
        path = root / entry["prepared"]
        if not path.is_file():
            continue
        with Image.open(path) as im:
            images[variant] = im.convert("RGBA")
    canvas = render_preview(logos, images)
    dest = dest or root / "assets" / "brand" / "preview.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(dest, "PNG")
    return dest


def sample_logo_colors(img: Image.Image) -> tuple[str, str] | None:
    """(gold, blue) hex: most frequent warm and cool colors after 32-color quantize.

    Near-white, near-black and grey (low saturation) colors are ignored.
    """
    rgba = img.convert("RGBA")
    flat = Image.new("RGB", rgba.size, (255, 255, 255))
    flat.paste(rgba, mask=rgba.getchannel("A"))
    flat.thumbnail((512, 512))
    q = flat.quantize(colors=32)
    palette = q.getpalette() or []
    counts = sorted(q.getcolors(maxcolors=256) or [], key=lambda c: (-c[0], c[1]))
    gold = blue = None
    for _count, idx in counts:
        r, g, b = palette[idx * 3 : idx * 3 + 3]
        if min(r, g, b) >= 225 or max(r, g, b) <= 40 or max(r, g, b) - min(r, g, b) < 30:
            continue
        if gold is None and r > b:
            gold = _hex((r, g, b))
        elif blue is None and b > r:
            blue = _hex((r, g, b))
        if gold and blue:
            return gold, blue
    return None


def _maybe_derive_white(data: dict, results: list[PrepResult], root: Path) -> None:
    """Derive the white logo from black when white is unusable or derive_from says so."""
    logos = data.get("logos", {})
    entry = logos.get("white")
    by_variant = {r.variant: r for r in results}
    white_res, black_res = by_variant.get("white"), by_variant.get("black")
    if not entry or white_res is None:
        return
    if white_res.status == "ready" and entry.get("derive_from") != "black":
        for key in _DERIVED_KEYS:
            entry.pop(key, None)
        return

    if black_res is None or black_res.status != "ready" or black_res.output is None:
        white_res.notes.append("white not derived: black logo is not ready")
        entry["note"] = "; ".join(white_res.notes)
        for key in _DERIVED_KEYS:
            entry.pop(key, None)
        return

    mark_dest = root / entry["mark"] if entry.get("mark") else None
    derived = derive_white(black_res.output, root / entry["prepared"], black_res.mark, mark_dest)
    results.append(derived)
    if derived.status != "derived":
        white_res.notes.extend(derived.notes)
        entry["note"] = "; ".join(white_res.notes)
        return

    entry["original_source"] = entry["source"]
    entry["original_source_note"] = _original_source_note(entry["source"], white_res.notes)
    entry["status"] = "derived"
    entry["derived_from"] = "black"
    entry["derived_source"] = logos["black"]["source"]
    entry["note"] = DERIVED_NOTE
    entry["review"] = entry.get("review") or "pending"
    entry["mark_status"] = "ready" if derived.mark else "skipped"


def run(kit_path: Path, root: Path) -> tuple[list[PrepResult], int]:
    data = json.loads(kit_path.read_text(encoding="utf-8"))
    results: list[PrepResult] = []
    for variant in VARIANTS:
        entry = data.get("logos", {}).get(variant)
        if not entry:
            continue
        mark = root / entry["mark"] if entry.get("mark") else None
        res = prepare_logo(root / entry["source"], root / entry["prepared"], variant, mark)
        results.append(res)
        entry["status"] = res.status
        entry["note"] = "; ".join(res.notes)
        entry["mark_status"] = "ready" if res.mark else "skipped"

    _maybe_derive_white(data, results, root)

    full = next((r for r in results if r.variant == "full_color" and r.output), None)
    if full is not None:
        with Image.open(full.output) as im:
            sampled = sample_logo_colors(im)
        if sampled:
            data["logo_colors"].update(
                gold=sampled[0],
                blue=sampled[1],
                sampled=True,
                note=f"sampled by prepare_logos from {data['logos']['full_color']['source']} "
                "(Pillow quantize, 32 colors; most frequent warm and cool colors)",
            )

    kit_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    code = 1 if any(r.status == "error" for r in results) else 0
    return results, code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kit", type=Path, default=DEFAULT_KIT_PATH, help="brand_kit.json path")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="base for relative paths")
    parser.add_argument(
        "--preview", action="store_true", help="also write assets/brand/preview.png"
    )
    args = parser.parse_args(argv)

    def rel(path: Path) -> str:
        try:
            return path.relative_to(args.root).as_posix()
        except ValueError:
            return str(path)

    results, code = run(args.kit, args.root)
    for r in results:
        if r.status == "derived" and r.output:
            print(f"[DERIVED ] {r.variant:6} from {r.source.name} -> {rel(r.output)} (pending review)")
            if r.mark:
                print(f"           -> {rel(r.mark)}")
            continue
        size = f" {r.size[0]}x{r.size[1]}" if r.size else ""
        print(f"[{r.status.upper():8}] {r.variant:10} {r.source.name}{size}")
        if r.output:
            print(f"           -> {r.output}")
        if r.mark:
            print(f"           -> {r.mark}")
        for note in r.notes:
            print(f"           - {note}")
    kit = json.loads(args.kit.read_text(encoding="utf-8"))
    lc = kit.get("logo_colors", {})
    print(f"logo_colors: gold={lc.get('gold')} blue={lc.get('blue')} sampled={lc.get('sampled')}")
    print(f"updated {args.kit}")
    if args.preview:
        print(f"preview -> {rel(make_preview(args.kit, args.root))}")
    return code


if __name__ == "__main__":
    sys.exit(main())
