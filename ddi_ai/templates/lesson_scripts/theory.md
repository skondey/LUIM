{# Theory lessons (LessonType "theory", "review", "summary"): explanation first,
   an optional worked demonstration, then a check of understanding. #}
{% import "sections/title_card.md" as title_card %}
{% import "sections/concept.md" as concept %}
{% import "sections/demo.md" as demo_section %}
{% import "sections/exercise.md" as exercise %}
{% import "sections/summary.md" as summary %}
{{ title_card.render(lesson, "theory") }}
{{ concept.render(lesson, "Key ideas", show_objectives=true) }}
{{ demo_section.render(lesson) }}
{{ exercise.render(lesson, "Check your understanding") }}
{{ summary.render(lesson, "Summary") }}
