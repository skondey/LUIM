{# Demo: shot type follows the lesson's DemoKind; omitted when kind is "none". #}
{% import "_code.md" as code %}
{% macro render(lesson) %}
{% if lesson.has_demo %}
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
