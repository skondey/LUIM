{# Hands-on lessons (LessonType "hands-on", "demo", "lab", or any practical lesson):
   short concept, demonstration, then the learner's turn. #}
{% import "sections/title_card.md" as title_card %}
{% import "sections/concept.md" as concept %}
{% import "sections/demo.md" as demo_section %}
{% import "sections/exercise.md" as exercise %}
{% import "sections/summary.md" as summary %}
{{ title_card.render(lesson, "hands_on") }}
{{ concept.render(lesson, "What you need to know", show_objectives=true) }}
{{ demo_section.render(lesson) }}
{{ exercise.render(lesson, "Your turn") }}
{{ summary.render(lesson, "Recap") }}
