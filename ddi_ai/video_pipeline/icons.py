"""Tool icons for demos and slides (C4; Req 2.16, 3.9).

:func:`detect_tool` maps a demo's commands (first word, ``sudo`` skipped) or a
concept keyword to one of :data:`TOOLS`. :func:`tool_icon` returns that tool's
icon as an RGBA image plus where it came from and its licence:

1. ``assets/icons/<tool>.png`` - an icon file someone added (official artwork
   used under its owner's brand guidelines, or Simple Icons rendered to PNG);
2. ``assets/icons/<tool>.svg`` rasterised with ``cairosvg`` when that optional
   package is installed (Simple Icons SVGs are CC0-1.0);
3. otherwise a **generated text badge**: a rounded square in the course's brand
   accent colour with a short label (``K8s``, ``Py``, ...) in a WCAG-checked
   text colour. No third-party artwork is copied or invented.

The licence of each file comes from ``assets/icons/icons.json``
(``{"docker": {"source": "...", "licence": "..."}}``); see
``assets/icons/README.md`` for how to add official icons (and respect the
trademark rules of their owners). ``python -m ddi_ai.video_pipeline.icons
--write`` writes the badges as PNGs into ``assets/icons/`` for review.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw

from ddi_ai.brand.kit import REPO_ROOT

logger = logging.getLogger(__name__)

ICONS_DIR = REPO_ROOT / "assets" / "icons"
MANIFEST = "icons.json"
BADGE_LICENCE = "generated text badge (LUIM; brand-kit colours; no third-party artwork)"

# tool -> command words / keywords that identify it (checked in this order).
TOOLS: dict[str, tuple[str, ...]] = {
    "docker": ("docker", "docker-compose", "dockerd", "dockerfile", "compose"),
    "kubernetes": ("kubectl", "kubernetes", "k8s", "minikube", "helm", "kubeadm", "k3s"),
    "terraform": ("terraform",),
    "ansible": ("ansible", "ansible-playbook", "ansible-galaxy", "ansible-inventory"),
    "jenkins": ("jenkins", "jenkins-cli"),
    "aws": ("aws", "eksctl", "sam"),
    "github": ("gh", "github"),
    "git": ("git",),
    "nginx": ("nginx",),
    "python": ("python", "python3", "pip", "pip3", "pytest", "pipx", "uv"),
    "linux": ("apt", "apt-get", "yum", "dnf", "apk", "systemctl", "journalctl", "uname", "linux", "chmod", "chown",
              "useradd", "ps", "top", "df", "free"),
    "bash": ("bash", "sh", "zsh", "echo", "ls", "cd", "cat", "grep", "curl", "export", "mkdir", "pwd", "touch",
             "cp", "mv", "rm", "head", "tail", "less", "wget", "env", "which"),
}  # fmt: skip
LABELS = {
    "docker": "Docker", "kubernetes": "Kubernetes", "terraform": "Terraform", "ansible": "Ansible",
    "jenkins": "Jenkins", "aws": "AWS", "github": "GitHub", "git": "Git", "nginx": "NGINX",
    "python": "Python", "linux": "Linux", "bash": "Bash",
}  # fmt: skip
BADGE_TEXT = {
    "docker": "Dkr", "kubernetes": "K8s", "terraform": "TF", "ansible": "Ans", "jenkins": "Jen", "aws": "AWS",
    "github": "GH", "git": "Git", "nginx": "NGX", "python": "Py", "linux": "Lx", "bash": "$_",
}  # fmt: skip
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_GENERIC = frozenset({"bash"})  # shell basics: only when nothing more specific is found


def _first_word(command: str) -> str:
    words = command.strip().split()
    while words and (words[0] in ("sudo", "time", "env") or "=" in words[0]):
        words = words[1:]
    return words[0].lower().rsplit("/", 1)[-1] if words else ""


def _lookup(word: str) -> str | None:
    for tool, names in TOOLS.items():
        if word in names:
            return tool
    return None


def detect_tool(commands: Iterable[str] = (), text: str = "") -> str | None:
    """The tool a demo is about: first specific command tool, else a keyword in ``text``, else shell."""
    found_generic: str | None = None
    for command in commands:
        tool = _lookup(_first_word(command))
        if tool and tool not in _GENERIC:
            return tool
        found_generic = found_generic or tool
    for word in _WORD.findall(text.lower()):
        tool = _lookup(word)
        if tool and tool not in _GENERIC:
            return tool
    return found_generic


@dataclass(frozen=True)
class ToolIcon:
    tool: str
    image: Image.Image  # RGBA, size x size
    source: str  # repo-relative file, or "generated"
    licence: str


@lru_cache(maxsize=1)
def _manifest() -> dict[str, dict[str, str]]:
    path = ICONS_DIR / MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _licence(tool: str, fallback: str) -> str:
    return str(_manifest().get(tool, {}).get("licence") or fallback)


def _contain(image: Image.Image, size: int) -> Image.Image:
    image = image.convert("RGBA")
    image.thumbnail((size, size), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(image, ((size - image.width) // 2, (size - image.height) // 2), image)
    return out


def _rasterise_svg(path: Path, size: int) -> Image.Image | None:
    try:
        import cairosvg  # type: ignore[import-not-found]  # optional
    except ImportError:
        return None
    try:
        png = cairosvg.svg2png(url=str(path), output_width=size, output_height=size)
    except Exception as exc:  # malformed SVG, cairo errors
        logger.warning("cannot rasterise %s: %s", path, exc)
        return None
    return Image.open(io.BytesIO(png)).convert("RGBA")


def badge(tool: str, size: int, fill: str, text_color: str) -> Image.Image:
    """Rounded-square text badge (``fill`` and ``text_color`` are brand-kit colours, contrast-checked)."""
    from ddi_ai.video_pipeline.slides import _rgb, _text_width, find_fonts

    scale = 4  # supersample for smooth edges
    big = size * scale
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, big - 1, big - 1], radius=big // 5, fill=(*_rgb(fill), 255))
    label = BADGE_TEXT.get(tool, tool[:3].title())
    fonts = find_fonts()
    font_size = int(big * 0.46)
    font = fonts.get("heading", font_size)
    while font_size > 8 and _text_width(font, label) > big * 0.8:
        font_size -= 4
        font = fonts.get("heading", font_size)
    box = draw.textbbox((0, 0), label, font=font)
    x = (big - (box[2] - box[0])) / 2 - box[0]
    y = (big - (box[3] - box[1])) / 2 - box[1]
    draw.text((x, y), label, font=font, fill=(*_rgb(text_color), 255))
    return img.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=128)
def _cached_icon(tool: str, size: int, fill: str, text_color: str, icons_dir: str) -> ToolIcon:
    folder = Path(icons_dir)
    png = folder / f"{tool}.png"
    if png.is_file():
        try:
            with Image.open(png) as raw:
                image = _contain(raw, size)
            return ToolIcon(tool, image, _rel(png), _licence(tool, "see assets/icons/CREDITS.md"))
        except OSError as exc:
            logger.warning("cannot read icon %s: %s", png, exc)
    svg = folder / f"{tool}.svg"
    if svg.is_file():
        image = _rasterise_svg(svg, size)
        if image is not None:
            return ToolIcon(tool, _contain(image, size), _rel(svg), _licence(tool, "CC0-1.0 (Simple Icons)"))
    return ToolIcon(tool, badge(tool, size, fill, text_color), "generated", BADGE_LICENCE)


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def tool_icon(
    tool: str | None, size: int, *, fill: str, text_color: str, icons_dir: str | Path | None = None
) -> ToolIcon | None:
    """Icon of ``tool`` (see module docstring), or None for an unknown / missing tool."""
    if not tool or tool not in TOOLS:
        return None
    return _cached_icon(tool, int(size), fill.lower(), text_color.lower(), str(icons_dir or ICONS_DIR))


def tool_label(tool: str | None) -> str:
    return LABELS.get(tool or "", (tool or "").title())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the generated tool badges into assets/icons/.")
    parser.add_argument("--write", action="store_true", help="write <tool>.png badges (existing files are kept)")
    parser.add_argument("--size", type=int, default=256)
    args = parser.parse_args(list(argv) if argv is not None else None)
    from ddi_ai.brand.kit import load_brand_kit
    from ddi_ai.branding.render import default_render_snapshot, kit_from_snapshot
    from ddi_ai.video_pipeline.slides import SlideStyle, ensure_contrast

    # A standalone CLI has no run: the badges use the Default_Branding render fields (Req 32.4).
    base = load_brand_kit()
    style = SlideStyle.from_kit(kit_from_snapshot(default_render_snapshot(base_kit=base), base), domain="software")
    text_color, _ = ensure_contrast(style.background, style.accent)
    for tool in TOOLS:
        target = ICONS_DIR / f"{tool}.png"
        if not args.write:
            print(f"{tool}: {'present' if target.exists() else 'badge (generated at render time)'}")
            continue
        if target.exists():
            print(f"{tool}: kept existing {target.name}")
            continue
        ICONS_DIR.mkdir(parents=True, exist_ok=True)
        badge(tool, args.size, style.accent, text_color).save(target, format="PNG")
        print(f"{tool}: wrote {target.name} ({BADGE_LICENCE})")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["BADGE_LICENCE", "ICONS_DIR", "LABELS", "TOOLS", "ToolIcon", "badge", "detect_tool", "tool_icon", "tool_label"]
