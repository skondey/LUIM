Build a topic map for the program below from the numbered sources.

Program: {{program}}
Target learner level: {{level}}
Output language: {{language}}
Domain hint (pre-classified from the program name; correct it if the sources show otherwise): {{domain_hint}}
Domain notes: {{domain_notes}}
Available source ids: {{source_ids}}

What to produce (one JSON object):

- `resolved_name`: the canonical name of the subject (for example "Contract Law",
  "Calculus" or "Docker").
- `domain`: one of {{domains}}.
- `summary`: two or three sentences describing the subject, based on the sources.
- `categories`: 3 to 8 broad areas, ordered from foundational to advanced, when
  the sources support them (for example, for Contract Law: formation,
  consideration, performance and breach, remedies; for Calculus: limits,
  derivatives, integrals, applications; for Docker: images, containers,
  networking, Compose).
- `concepts`: 10 to 40 key concepts. For each one:
  - `id`: short lowercase slug, unique (for example "offer-and-acceptance",
    "chain-rule" or "multi-stage-builds").
  - `name`, `summary` (one short sentence), `category` (exactly one of `categories`).
  - `difficulty`: beginner, intermediate or advanced.
  - `prerequisites`: ids of other concepts in this map that a learner must know first.
    Only ids from this map; no cycles.
  - `source_ids`: ids from the available source ids that support the concept.
  - `out_of_scope` / `suggested_home`: see the system rules.
  - `confidence`: 0 to 1.
- `scope_notes`: short notes about gaps in the sources or scope decisions.

Size limits (the answer must fit in one reply; keep it compact):

- At most 40 concepts. Prefer 20 to 35 for a full course topic.
- Each concept `summary`: at most 25 words.
- Overall `summary`: at most 60 words.
- At most 10 categories (3 to 8 is typical).
- `scope_notes`: at most 5 short items.
- `source_ids`: at most 3 per concept.
- Output minified JSON (no indentation, no line breaks between fields).

Write names and summaries in the output language. Use only the sources and
refer to them by S-id. Do not include URLs or dates. Output the JSON object only.

Sources:

{{source_pack}}
