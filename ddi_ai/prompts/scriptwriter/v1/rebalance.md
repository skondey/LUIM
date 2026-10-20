Your script above talks more than it demonstrates. This is a demo-heavy technical lesson: learners must SEE every command, tool and feature while you talk about it.

Problems found:
{{issues}}

Demo shots are {{ratio}} of the lesson now; at least {{target}} is required (about {{demo_words}} of {{target_words}} spoken words in "demo_segments").

Rewrite the whole lesson as one JSON object with the same schema:
- Move explanations out of the "concept" narration into "demo_segments": explain each idea while its command is typed and its output appears. Keep "concept" a short overview.
- Every command shown or named in "concepts" must be typed in a demo segment.
- Each segment has a "concept", a short "keyword", 1-4 terminal "samples" ("$ <command>", language "bash") and "narration" that says what is typed and why, then what to look for in the output. Never quote exact output, IDs or numbers you have not seen; the output is recorded later.
- All segments run in order in ONE fresh sandbox. Use only commands supported by the research.
- Same facts, citations and rules as before. Minified JSON, no prose.
