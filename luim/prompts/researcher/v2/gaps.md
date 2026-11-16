Extend an existing topic map with NEW concepts that close coverage gaps, using ONLY the new numbered sources below.

Subject: {{subject}}
Domain: {{domain}}
Domain notes: {{domain_notes}}
Output language: {{language}}

Existing categories (reuse one when it fits; add a new category only when none fits):
{{categories}}

Existing concepts (id | name | category). Do NOT repeat them. New concepts may list
their ids as prerequisites:
{{existing}}

Coverage gaps to close (gap name -> new source ids fetched for it):
{{gaps}}

Available NEW source ids: {{source_ids}}

Rules:

- Add a concept only when the new sources support it. Cite only the NEW source ids
  above in `source_ids` (at least one per concept). Never cite older sources.
- Never invent facts, numbers, doses, laws or versions. If the sources do not
  support a gap, leave that gap out entirely (it will be reported as not covered).
- Safety-related gaps: describe only what the sources state, educationally; no
  personal medical, legal or financial advice.
- 1 to 4 concepts per gap; at most {{max_concepts}} concepts in total.
- Each concept: `id` (short lowercase slug, not an existing id), `name`, `summary`
  (at most 25 words), `category`, `difficulty` (beginner, intermediate or advanced),
  `prerequisites` (existing or new concept ids; no cycles), `source_ids`,
  `confidence` (0 to 1), and `gap` (the exact gap name it closes).
- `categories`: only the NEW categories you used (may be empty).
- `scope_notes`: at most 3 short notes, e.g. which gap the sources did not cover.

Return one minified JSON object:
{"categories":[],"concepts":[{"id":"","name":"","summary":"","category":"","difficulty":"beginner","prerequisites":[],"source_ids":[],"confidence":0.7,"gap":""}],"scope_notes":[]}
No URLs, no dates, no prose.

New sources:

{{source_pack}}
