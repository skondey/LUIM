# Slide backgrounds

Photos used behind the text of lesson video slides (title cards, concept
slides, code slides around the code panel, outros). Rendering lives in
`ddi_ai/video_pipeline/slides.py`; settings are `video.backgrounds` in
`config/base.yaml`.

## Layout

```
assets/backgrounds/
  <theme>/      images for one subject theme
  any/          images used when the theme folder is empty or missing
  CREDITS.md    source + licence of every file (required, see below)
```

`<theme>` is a subject theme key from `discovery/brand_kit.json`
(`ddi_ai.brand.kit.theme_for`): `default`, `technology`, `engineering`,
`science`, `mathematics`, `health`, `psychology`, `business`, `law`,
`humanities`, `language`, `arts`, `trades`, `other`. Software, cloud, data and
security courses all use `technology`; finance uses `business`; education uses
`humanities`; gemology uses `default`.

Formats: `.jpg`, `.jpeg`, `.png`, `.webp`. Landscape images of at least
1920x1080 work best; others are scaled and center-cropped to fill the frame.
Each slide picks an image deterministically (per lesson and slide), then blurs
it (`blur_radius`) and washes it with the theme background color
(`overlay_opacity`) so text keeps WCAG AA contrast. Where a photo is still too
busy behind the text, a translucent panel is added automatically.

With `mode: auto` (default) photos are used when any exist for the theme (or
in `any/`), otherwise slides get a brand-color gradient. Adding, removing or
replacing an image re-renders affected lesson videos on the next run.

## Licensing (read before adding files)

- Only add images you own or that are licensed for commercial use, e.g. the
  [Unsplash licence](https://unsplash.com/license),
  the [Pexels licence](https://www.pexels.com/license/), or your own photos.
- Photos showing identifiable people need a model release, or a licence that
  explicitly permits commercial use of the people shown. Stock-site licences do
  not always cover this; when unsure, use photos without recognisable people.
- Do not use images with third-party logos, trademarks or watermarks.
- List every file in `CREDITS.md`: file path, source URL, author and licence.
  A file without a credits entry should not be committed.
