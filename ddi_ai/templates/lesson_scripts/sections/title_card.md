{# Title card: always a slide. Brand fields are optional placeholders. #}
{% macro render(lesson, family) %}
<!-- section: title_card | shot: slide | lesson: {{ lesson.lesson_id }} | family: {{ family }} -->
# {{ lesson.lesson_title }}

{{ lesson.course_title }} - Season {{ lesson.season_number }}, Lesson {{ lesson.lesson_number }} - {{ lesson.duration_minutes }} min

{% if lesson.brand_name %}
Brand: {{ lesson.brand_name }}

{% endif %}
{% if lesson.presenter_name %}
Presenter: {{ lesson.presenter_name }}

{% endif %}
{% if lesson.hook %}
> {{ lesson.hook }}

{% endif %}
{% if lesson.prerequisites %}
Before you start: {{ lesson.prerequisites | join(", ") }}

{% endif %}
{% endmacro %}
