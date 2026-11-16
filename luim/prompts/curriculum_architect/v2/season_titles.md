Course subject: {{subject}}

The seasons below were re-partitioned, so some current titles are mechanical
(for example "Fundamentals & Running containers (Part 1)"). For EVERY season give:

- "title": at most {{max_title_words}} words, describing what its lessons teach. No "(Part N)", no season numbers.
- "short_title": at most {{max_short_words}} words, for a thumbnail.
- "summary": at most {{max_summary_words}} words, based only on the lesson titles.

Titles must be unique across the course. Keep a current title when it already fits.

Seasons (number, current title, lesson titles in order):
{{seasons}}

Return one minified JSON object:
{"seasons":[{"number":1,"title":"","short_title":"","summary":""}]}
