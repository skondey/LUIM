# Tool icons

Icons shown in demo videos: in the terminal title bar and the side panel of the
split layout (`video.demo.layout: split`). They are picked by
`ddi_ai/video_pipeline/icons.py` from the demo's commands (`docker ...` ->
`docker`, `kubectl ...` -> `kubernetes`, ...) or the shot's concept keyword.

Known tools: `docker`, `kubernetes`, `git`, `github`, `linux`, `python`, `aws`,
`terraform`, `jenkins`, `ansible`, `nginx`, `bash`.

## Lookup order

For a tool `<tool>`:

1. `assets/icons/<tool>.png` (any size; drawn square, transparent background recommended);
2. `assets/icons/<tool>.svg`, rasterised only when the optional `cairosvg`
   package is installed (`pip install cairosvg`; it needs the Cairo library);
3. otherwise a generated text badge (`K8s`, `Py`, `$_`, ...) drawn in the
   course's brand-kit accent colour with a WCAG-AA checked label. Badges contain
   no third-party artwork.

The renderer records the icon's source and licence on each demo shot of the
lesson EDL (`videos/<lesson>.edl.json`: `icon_source`, `icon_licence`).

To review the badges, or to start from them, write them as PNGs:

```bash
python -m ddi_ai.video_pipeline.icons          # what each tool uses now
python -m ddi_ai.video_pipeline.icons --write  # writes <tool>.png badges (keeps existing files)
```

## Adding official icons

Tool logos are trademarks of their owners, even where the artwork itself is
openly licensed. Before adding one:

- Prefer [Simple Icons](https://simpleicons.org/) SVGs (the icon data is
  CC0-1.0). Save the SVG as `<tool>.svg`, or render it to `<tool>.png`.
- Read the owner's brand / trademark guidelines (Docker, the CNCF for
  Kubernetes, the Git project, GitHub, the Linux Foundation, the PSF for
  Python, AWS, HashiCorp, the Jenkins project, Red Hat for Ansible, F5 for
  NGINX). Use the logo only to name the tool being taught, unmodified, without
  implying endorsement. Some owners don't permit this; use the badge then.
- Add a line to `CREDITS.md` and an entry to `icons.json`:

```json
{
  "docker": {"source": "https://simpleicons.org/?q=docker", "licence": "CC0-1.0 icon data (Simple Icons); Docker is a trademark of Docker, Inc."}
}
```

Files without an `icons.json` entry are reported as "see assets/icons/CREDITS.md".
