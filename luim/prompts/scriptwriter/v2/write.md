Subject: {{subject}}
Domain: {{domain}}
Course: {{course_title}}
Flags: {{flags}}
Safety notes from research: {{safety_notes}}

## Lesson
{{lesson}}

Sections in this lesson's video (in order): {{sections}}
Target narration length: about {{target_words}} words in total ({{words_per_minute}} words per minute).
Code and terminal samples: {{code_rule}}
Demo segments: {{demo_rule}}

## Research snippets (the only facts you may use; "sources" are the ids to cite)
{{research}}

## Sources
{{sources}}

## Format example (FORMAT only; do not copy its content)
{"hook":"One sentence on why this lesson matters.","concepts":[{"heading":"Short heading","explanation":"Two to four sentences grounded in the research.","example":"A plain-language example.","code":null,"citations":["S1"]}],"demo_steps":["what the shot shows first","what it shows next"],"demo_samples":[],"demo_segments":[],"exercise_samples":[],"takeaways":["One thing to remember"],"narration":[{"section":"title_card","narration":"Spoken opening.","citations":[]},{"section":"concept","narration":"Spoken explanation.","citations":["S1"]},{"section":"summary","narration":"Spoken recap.","citations":[]}]}

Return one JSON object:
- "hook": one sentence, at most 40 words
- "concepts": 2-6 points {"heading", "explanation", "example" (or null), "code" ({"code", "language", "caption"} or null), "citations"}
- "demo_steps": up to 12 short steps of what the demo shot shows (empty when the lesson has no demo)
- "demo_samples" / "exercise_samples": [{"code", "language", "caption"}] (empty unless code is allowed)
- "demo_segments": [{"concept", "keyword", "steps", "samples", "narration", "citations"}] (see the demo segments rule)
- "takeaways": 2-6 short lines
- "narration": one entry per section listed above (demo segments carry their own narration): {"section", "narration", "citations"}
Minified JSON, no prose.
