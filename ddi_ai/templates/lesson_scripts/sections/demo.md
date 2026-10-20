{# Demo: shot type follows the lesson's DemoKind; omitted when kind is "none".
   Demo-heavy technical lessons have demo_segments: one screen_capture section per
   segment (narrate-over-demo), each with its own commands. #}
{% import "_code.md" as code %}
{% macro render(lesson) %}
{% if lesson.has_demo and lesson.demo_segments %}
{% for segment in lesson.demo_segments %}
<!-- section: demo | shot: screen_capture | demo: screen_capture | demo_id: demo_{{ "%02d" % loop.index }} | concept: {{ segment.marker_concept }}{% if segment.marker_keyword %} | keyword: {{ segment.marker_keyword }}{% endif %} -->
## {{ lesson.demo_heading }} {{ loop.index }}: {{ segment.heading }}

{{ lesson.demo_guidance }}

{% if segment.steps %}
{% for step in segment.steps %}
{{ loop.index }}. {{ step }}
{% endfor %}

{% endif %}
{% for sample in segment.samples %}
{{ code.block(sample) }}
{% endfor %}
{% endfor %}
{% elif lesson.has_demo %}
<!-- section: demo | shot: {{ lesson.demo_shot }} | demo: {{ lesson.demo.kind }} -->
## {{ lesson.demo_heading }}

{{ lesson.demo_guidance }}

{% if lesson.illustration_note %}
> {{ lesson.illustration_note }}

{% endif %}
{% if lesson.demo.steps %}
{% for step in lesson.demo.steps %}
{{ loop.index }}. {{ step }}
{% endfor %}

{% endif %}
{% for sample in lesson.demo_samples %}
{{ code.block(sample) }}
{% endfor %}
{% endif %}
{% endmacro %}
