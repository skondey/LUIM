"""Example tests for the deterministic Diagram_Renderer layout (task 17.8; Req 31.13-31.15, 31.18).

Text is measured with the real brand fonts (``assets/fonts``) and colours come
from the real ``discovery/brand_kit.json``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ddi_ai.brand.kit import AA_GRAPHICS, AA_TEXT, contrast_ratio, load_brand_kit
from ddi_ai.video_pipeline.slides import find_fonts
from ddi_ai.visuals.layout import (
    LayoutError,
    LayoutSettings,
    TextMeasurer,
    layout,
    layout_issues,
    longest_path_layers,
    plan_colours,
    scaled_min_font,
    text_colour_on,
)
from ddi_ai.visuals.palette import lesson_palette
from ddi_ai.visuals.spec.model import (
    VISUAL_TYPES,
    Category,
    CodeBlock,
    Connection,
    DiagramModel,
    DiagramSpecError,
    Element,
)

CATS = (Category("svc", "Service"), Category("db", "Database"))
CODE = {
    "c1": [
        "FROM python:3.12-slim",
        "WORKDIR /app",
        "COPY . .",
        "RUN pip install -r requirements.txt",
        'CMD ["python", "app.py"]',
    ]
}


def _model(visual_type: str = "architecture", **overrides) -> DiagramModel:
    fields = dict(
        visual_type=visual_type,
        visual_id="v1",
        title="Request path",
        categories=CATS,
        elements=(
            Element("api", "svc", "API Gateway"),
            Element("app", "svc", "App Server"),
            Element("pg", "db", "Postgres"),
        ),
        connections=(Connection("api", "->", "app", "HTTP"), Connection("app", "->", "pg", "SQL")),
        code_blocks=(CodeBlock("c1", 1, 5),) if visual_type == "code_highlight" else (),
    )
    fields.update(overrides)
    return DiagramModel(**fields)


def _assert_clean(result) -> None:
    assert layout_issues(result) == []
    for _name, rect in result.boxes():
        assert result.region.contains(rect)
        assert not rect.intersects(result.caption_safe_area)
    for _name, block in result.texts():
        assert block.size >= result.min_font_size


# --------------------------------------------------------------------------- #
# Frame geometry and settings
# --------------------------------------------------------------------------- #


def test_min_font_scales_with_frame_height():
    assert scaled_min_font(1080) == 30
    assert scaled_min_font(720) == 20
    assert scaled_min_font(2160) == 60
    assert LayoutSettings().font_sizes() == (36, 34, 32, 30)


def test_settings_from_config_and_bounds():
    cfg = SimpleNamespace(
        visuals=SimpleNamespace(caption_safe_area_pct=20),
        video=SimpleNamespace(demo=SimpleNamespace(min_font_px=24)),
    )
    s = LayoutSettings.from_config(cfg)
    assert (s.caption_safe_area_pct, s.min_font) == (20.0, 24)
    assert s.region.h == 1080 - 216
    assert s.caption_area.y == s.region.bottom
    assert LayoutSettings.from_config(SimpleNamespace()) == LayoutSettings()
    for pct in (9, 26):
        with pytest.raises(ValueError, match="caption_safe_area_pct"):
            LayoutSettings(caption_safe_area_pct=pct)


# --------------------------------------------------------------------------- #
# Placement per Visual type
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("visual_type", VISUAL_TYPES)
def test_every_visual_type_lays_out_inside_the_visual_region(visual_type):
    result = layout(_model(visual_type), code=CODE)
    assert result.visual_type == visual_type
    assert {e.id for e in result.elements} == {"api", "app", "pg"}
    _assert_clean(result)


def test_layered_layout_runs_left_to_right_with_a_legend():
    result = layout(_model("flow"))
    xs = [result.element(i).rect.x for i in ("api", "app", "pg")]
    assert xs == sorted(xs) and len(set(xs)) == 3
    assert result.font_size == 36  # preferred size fits
    assert [e.category for e in result.legend] == ["svc", "db"]
    assert [e.name for e in result.legend] == ["Service", "Database"]
    assert all(c.label is not None for c in result.connections)


def test_single_category_has_no_legend():
    model = _model(elements=(Element("a", "svc", "A"), Element("b", "svc", "B")), connections=())
    assert layout(model).legend == ()


def test_longest_path_layers_ignore_back_edges_and_reverse_arrows():
    model = _model(
        connections=(Connection("api", "->", "app"), Connection("app", "->", "pg"), Connection("pg", "->", "api"))
    )
    assert longest_path_layers(model) == {"api": 0, "app": 1, "pg": 2}
    reversed_model = _model(connections=(Connection("app", "<-", "api"),))
    assert longest_path_layers(reversed_model) == {"api": 0, "app": 1, "pg": 0}


def test_sequence_uses_lanes_lifelines_and_message_rows():
    result = layout(_model("sequence"))
    headers = [result.element(i).rect for i in ("api", "app", "pg")]
    assert len({r.y for r in headers}) == 1
    assert headers[0].cx < headers[1].cx < headers[2].cx
    assert [g.kind for g in result.guides] == ["lifeline"] * 3
    rows = [c.points[0][1] for c in result.connections]
    assert rows == sorted(rows) and len(set(rows)) == 2
    _assert_clean(result)


def test_code_highlight_panel_holds_the_code_lines():
    result = layout(_model("code_highlight", elements=(), connections=()), code=CODE)
    (block,) = result.code_blocks
    assert block.text.lines == tuple(CODE["c1"])
    assert block.text.font == "mono"
    assert block.rect.contains(block.text.rect)
    _assert_clean(result)


def test_caption_safe_area_is_respected_at_other_resolutions():
    settings = LayoutSettings(width=1280, height=720, caption_safe_area_pct=25)
    result = layout(_model(), settings=settings)
    assert result.caption_safe_area.y == 540
    assert result.min_font_size == 20
    assert all(rect.bottom <= 540 for _n, rect in result.boxes())
    _assert_clean(result)


def test_layout_is_deterministic():
    model = _model("architecture")
    assert layout(model) == layout(model, measurer=TextMeasurer(find_fonts()))


# --------------------------------------------------------------------------- #
# Fit failures (Req 31.18)
# --------------------------------------------------------------------------- #


def test_too_many_elements_is_an_invalid_spec_naming_what_does_not_fit():
    elements = tuple(Element(f"n{i}", "svc", f"Step {i}") for i in range(30))
    connections = tuple(Connection(f"n{i}", "->", f"n{i + 1}") for i in range(29))
    with pytest.raises(LayoutError) as info:
        layout(_model("flow", elements=elements, connections=connections))
    err = info.value
    assert isinstance(err, DiagramSpecError)
    assert "fit" in {i.rule for i in err.issues}
    assert "n29" in err.elements
    assert "n0" not in err.elements  # the first columns fit
    assert all(i.message for i in err.issues)


def test_slot_collision_is_reported_as_an_overlap_naming_both_elements():
    elements = (Element("a", "svc", "Alpha", slot=(0, 0)), Element("b", "db", "Beta", slot=(0, 0)))
    with pytest.raises(LayoutError) as info:
        layout(_model(elements=elements, connections=()))
    assert "overlap" in {i.rule for i in info.value.issues}
    assert {"a", "b"} <= set(info.value.elements)


# --------------------------------------------------------------------------- #
# Contrast (Req 31.13)
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def kit():
    return load_brand_kit()


@pytest.mark.parametrize("visual_type", ["architecture", "sequence", "timeline", "code_highlight"])
def test_colour_plan_meets_text_and_graphic_contrast(kit, visual_type):
    model = _model(visual_type)
    palette = lesson_palette(kit, "default", {model.visual_id: list(model.categories)})
    result = layout(model, palette, code=CODE)
    plan = plan_colours(result, palette, kit)
    assert plan.passes, plan.failures
    assert all(r.ratio >= AA_TEXT for r in plan.results if r.kind == "text")
    assert all(r.ratio >= AA_GRAPHICS for r in plan.results if r.kind == "graphic")
    assert {f"label:{e.id}" for e in result.elements} <= set(plan.text_colours)


def test_text_colour_prefers_brand_colours_and_falls_back_to_ensure_contrast(kit):
    navy = "#081a45"
    on_navy = text_colour_on([navy], kit)
    assert on_navy in (kit.colors.text.lower(), kit.colors.text_on_dark.lower())
    assert contrast_ratio(on_navy, navy) >= AA_TEXT
    grey = "#777777"
    assert contrast_ratio(text_colour_on([grey], kit), grey) >= AA_TEXT
