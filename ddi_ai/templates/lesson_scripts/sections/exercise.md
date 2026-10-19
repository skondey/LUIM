{# Exercise: instructions follow the PracticeModality; grading is either an
   automatic check or a rubric. Physical skills get a supervised-practice note. #}
{% import "_code.md" as code %}
{% macro render(lesson, heading) %}
{% if lesson.has_exercise %}
<!-- section: exercise | shot: slide | practice: {{ lesson.practice_modality }} -->
## {{ heading }}

{{ lesson.practice_guidance }}

{% if lesson.practice is not none and lesson.practice.task %}
Task: {{ lesson.practice.task }}

{% endif %}
{% for sample in lesson.exercise_samples %}
{{ code.block(sample) }}
{% endfor %}
{% if lesson.practice is not none and lesson.practice.auto_validatable and lesson.practice.validator_hint %}
How it is checked: {{ lesson.practice.validator_hint }}

{% elif lesson.practice is not none and lesson.practice.rubric %}
How it is graded:

{% for item in lesson.practice.rubric %}
- {{ item }}
{% endfor %}

{% endif %}
{% if lesson.supervised_practice_note %}
> Supervised practice: {{ lesson.supervised_practice_note }}

{% endif %}
{% endif %}
{% endmacro %}
