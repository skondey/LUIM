{# Summary: takeaways, falling back to the concept headings. #}
{% macro render(lesson, heading) %}
<!-- section: summary | shot: slide -->
## {{ heading }}

{% if lesson.takeaways %}
{% for item in lesson.takeaways %}
- {{ item }}
{% endfor %}
{% else %}
{% for point in lesson.concepts %}
- {{ point.heading }}
{% endfor %}
{% endif %}

{% if lesson.next_lesson_title %}
Next: {{ lesson.next_lesson_title }}
{% endif %}
{% endmacro %}
