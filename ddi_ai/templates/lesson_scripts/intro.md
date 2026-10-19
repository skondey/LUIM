{# Intro lessons (LessonType "intro"): why the topic matters and what the learner will do. #}
{% import "sections/title_card.md" as title_card %}
{% import "sections/concept.md" as concept %}
{% import "sections/demo.md" as demo_section %}
{% import "sections/exercise.md" as exercise %}
{% import "sections/summary.md" as summary %}
{{ title_card.render(lesson, "intro") }}
{{ concept.render(lesson, "Why this matters", show_objectives=true) }}
{{ demo_section.render(lesson) }}
{{ exercise.render(lesson, "Try it") }}
{{ summary.render(lesson, "What's next") }}
