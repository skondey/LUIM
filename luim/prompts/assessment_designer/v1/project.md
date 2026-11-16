Subject: {{subject}}
Write the {{kind}} specification: "{{title_hint}}".
Planned brief: {{brief_hint}}
Planned deliverables: {{deliverables_hint}}
Human review note: {{review_note}}
Physical skill note: {{physical_note}}

## Learning outcomes (every one must be assessed by a milestone or a rubric criterion)
{{outcomes}}

## Lessons it builds on
{{lessons}}

## Requirements
- {{min_milestones}} or more milestones, each with a title, a short description and the `learning_outcome_ids` it assesses (ids from the list only).
- Concrete deliverables the learner submits.
- A rubric of 3-8 observable criteria; each names one `learning_outcome_id`, `points` 1-5 and 1-3 `keywords`.
- Reference solution: {{solution_rule}}

## Format (example of the FORMAT only; do not copy its content)
{"title":"...","brief":"...","milestones":[{"title":"...","description":"...","learning_outcome_ids":["..."]}],"deliverables":["..."],"rubric":[{"criterion":"...","points":2,"keywords":["..."],"learning_outcome_id":"..."}],"reference_solution":{"language":"bash","code":"...","explanation":"..."}}

Return one JSON object only. Minified JSON, no prose.
