# Optional Remotion renderer (not implemented)

Slides are currently rendered with Pillow (`ddi_ai/video_pipeline/slides.py`) as
1920x1080 PNG frames. That keeps the pipeline Python-only and deterministic.
Remotion (React) can be added later for richer motion (animated diagrams,
lower thirds, callouts) without changing the rest of the pipeline.

## Contract to keep

The Video Producer (`ddi_ai/agents/video_producer.py`) builds an EDL where each
slide clip has a `template` (`title_card`, `concept`, `code`, `outro`), a frame
count, and its content (heading, bullets / reveal count, code sample). Each slide
clip becomes one video segment via `Compositor.slide()` → `ffmpeg.still_segment()`.

A Remotion renderer should produce, per slide clip, an MP4 segment that matches
the other segments exactly: 1920x1080, `video.fps` (30), yuv420p, H.264, no
audio, exactly `frames` frames. Then append it to `Compositor.segments` instead
of calling `still_segment`.

## Suggested setup

1. `npm create video@latest` in this folder; one composition per template.
2. Pass props as JSON: brand colors from `discovery/brand_kit.json` (subject
   theme via `ddi_ai.brand.kit.theme_for`), the logo chosen by
   `ddi_ai.brand.kit.pick_logo`, and fonts Fraunces / Inter.
3. Render: `npx remotion render <Composition> out.mp4 --props=props.json
   --frames=0-<frames-1> --codec=h264 --pixel-format=yuv420p`, run as an argv
   list (no shell), like the FFmpeg commands.
4. Keep the WCAG AA check: compute text colors in Python with
   `ddi_ai.video_pipeline.slides.ensure_contrast` and pass them as props, so
   Remotion never picks colors itself.
5. Gate it behind a config flag (for example `video.slide_renderer: remotion`)
   and fall back to Pillow when Node / Remotion is not installed.
