Course: {{course_title}}
Lesson: {{lesson_id}} - {{lesson_title}}

An accuracy review flagged the narration of the shots below. Rewrite ONLY these shots so every statement is factually correct.

## Flagged shots (current narration, the shot's commands for context, and the issues found)
{{shots}}

## Research snippets (the only facts you may use)
{{research}}

## Sources cited by this lesson
{{sources}}

Rules:
- Fix every issue listed for a shot. Each claim must be supported by the research snippets above; if it is not, remove it or phrase it as general guidance without attributing it to "the sources", "the documentation" or any other authority.
- Never invent citations, source names, URLs, version numbers or statistics.
- Keep the same language, tone and point of view as the current narration.
- Keep the length between "min_words" and "max_words" words for each shot.
- Do not change commands, shot ids or the order of shots. Do not return shots that are not listed above.
- Code in narration: {{code_rule}}
- "on_screen_text" is optional: give a short corrected caption only if the shot's on-screen wording must change, otherwise null.

Format example (FORMAT only; do not copy its content):
{"shots":[{"shot_id":"shot_02","narration":"Corrected spoken narration for the shot.","on_screen_text":null}]}

Return one JSON object {"shots": [{"shot_id", "narration", "on_screen_text"}]} with one entry per flagged shot. Minified JSON, no prose.
