{# Concept explanation: slides; code only when a concept carries a sample. #}
{% import "_code.md" as code %}
{% macro render(lesson, heading, show_objectives=false) %}
<!-- section: concept | shot: slide -->
## {{ heading }}

{% if show_objectives and lesson.objectives %}
In this lesson you will:

{% for item in lesson.objectives %}
- {{ item }}
{% endfor %}

{% endif %}
{% for point in lesson.concepts %}
### {{ point.heading }}

{{ point.explanation }}

{% if point.example %}
Example: {{ point.example }}

{% endif %}
{% if point.code %}
{{ code.block(point.code) }}
{% endif %}
{% endfor %}
{% endmacro %}
