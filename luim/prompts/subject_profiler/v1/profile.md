Plan the research for the program below.

Program: {{program}}
Target learner level: {{level}}
Output language for `field_description`: {{language}}

What to produce (one JSON object):

- `subject`: the canonical subject name as a learner would search for it
  (short, no parentheses; for example "Beekeeping", not "Apiculture (Beekeeping)").
- `domain`: the closest of {{domains}}. Use "other" when none fits.
- `field_description`: one neutral sentence describing the field, at most 40 words.
- `search_queries`: 4 to 6 web search queries that would find authoritative
  learning material (syllabi, official guidance, textbooks, standards
  overviews). Every query must contain the subject name. No URLs, no `site:`.
- `authoritative_source_types`: 2 to 6 generic kinds of trustworthy sources.
- `named_bodies`: 0 to 3 very well-known authoritative bodies, each
  `{"name": "...", "confidence": 0.0-1.0}`. Empty when unsure.
- `preferred_source_hints`: 0 to 8 domain-like hints (lowercase, no spaces,
  no scheme, at most 40 characters each).
- `review_required` (true/false) and `review_reason` (required when true, one short sentence).
- `safety_notes`: 0 to 4 short hazards or sensitivities (at most 15 words each).
- `practice_modalities`: 1 to 5 values from {{modalities}}, best first. Use
  "none" only alone, when no online practice is meaningful.
- `physical_skill`: true when real competence needs supervised physical practice.
- `confidence`: 0 to 1, how sure you are about this plan.

Keep the answer small. Output minified JSON (no indentation, no line breaks
between fields). Output the JSON object only.
