Subject: {{subject}}
Fill content for these widget types only: {{widget_types}}

## Lesson
{{lesson}}

## Format (examples of the FORMAT only; do not copy their content)
case_brief:
{"case_title":"Rivera v. Lin (fictional)","facts":"...","brief_fields":[{"label":"Issue","guidance":"..."},{"label":"Rule","guidance":"..."},{"label":"Application","guidance":"..."},{"label":"Conclusion","guidance":"..."}],"rubric":[{"criterion":"States the issue as a question","points":1,"keywords":["whether"]},{"criterion":"...","points":2,"keywords":["..."]}]}
scenario_chat:
{"persona_name":"Sam","persona_role":"new beekeeper","background":"...","tone":"worried","opening_line":"...","goals":["..."],"rubric":[{"criterion":"...","keywords":["..."]},{"criterion":"...","keywords":["..."]}]}
problem:
{"statement":"...","answer":42.5,"tolerance":0.1,"relative":false,"unit":"kg","explanation":"...","hints":["..."]}
document_editor:
{"template_markdown":"## Summary\n\nTODO\n\n## Recommendation\n\nTODO","required_headings":["Summary","Recommendation"],"min_words":150,"rubric":[{"criterion":"...","keywords":["..."]},{"criterion":"...","keywords":["..."]}]}

Return one JSON object with a key per requested widget type (case_brief, scenario_chat, problem, document_editor). Minified JSON, no prose.
