Subject: {{subject}}
Domain: {{domain}}
Flags: {{flags}}
Practice modalities suggested by research: {{modalities}}

Allowed demo kinds: {{demo_kinds}}
Allowed practice modalities: {{practice_modalities}}

## Decision format examples (examples of the FORMAT and reasoning only; do not copy their content)

Software lesson (operating a tool that a sandbox can run):
{"id":"s03e02","title":"Publishing container ports","short_title":"Publish container ports","summary":"Expose a container's port on the host so a browser can reach the service inside.","type":"hands-on","duration_minutes":10,"demo":{"kind":"screen_capture","rationale":"real commands in a sandbox","steps":["run nginx detached as web with -p 8080:80","curl localhost:8080","show docker ps port column"]},"practice":{"modality":"terminal_sandbox","rationale":"result is real, checkable state","task":"Run nginx as a container named web reachable on port 8080.","auto_validatable":true,"validator_hint":"container named web is running and port 8080 responds","rubric":[]}}

Law lesson (reasoning, no terminal):
{"id":"s02e04","title":"Elements of a valid contract","short_title":"Contract elements","summary":"Offer, acceptance, consideration and intention, and how to test a set of facts against them.","type":"theory","duration_minutes":12,"demo":{"kind":"slides","rationale":"structured comparison of elements","steps":["define each element","walk one fact pattern through the elements"]},"practice":{"modality":"case_analysis","rationale":"open-ended reasoning is rubric-graded","task":"Decide whether a contract formed in a short fact pattern and justify each element.","auto_validatable":false,"rubric":["identifies every element","applies each element to the facts","reaches a reasoned conclusion"]}}

Physical skill lesson (knife skills; technique cannot be checked online):
{"id":"s01e03","title":"The basic dice","short_title":"Basic dice","summary":"Grip, guiding hand and cutting motion for even cubes, plus how to keep fingers safe.","type":"hands-on","duration_minutes":8,"demo":{"kind":"animation","rationale":"motion graphics of grip and claw hand; no filmed footage","steps":["pinch grip","claw guiding hand","plank, stick, dice sequence"]},"practice":{"modality":"scenario_chat","rationale":"check understanding of technique and safety choices","task":"Talk through how you would dice an onion safely and evenly.","auto_validatable":false,"rubric":["describes grip and claw hand correctly","names the cut sequence","states a safety precaution"],"physical_practice_note":"Practice on real produce with a sharp knife under supervision; the course cannot check physical technique."}}

## Baseline curriculum (structure is fixed: ids, concepts, order, prerequisites)
Each lesson: id, title, concept id, type, minutes, prerequisite lesson ids, current demo kind, current practice modality.
{{baseline}}

## Concepts (the only facts you may use)
{{concepts}}

Return one JSON object:
- "seasons": [{"number", "title", "short_title" (<= 6 words), "summary"}]
- "lessons": [{"id", "title", "short_title" (<= 6 words), "summary" (<= 30 words), "type", "duration_minutes" (5-15), "demo": {"kind", "rationale", "steps"}, "practice": {"modality", "rationale", "task", "auto_validatable", "validator_hint", "rubric", "physical_practice_note"}}]
- "gaps": [{"name", "why", "season"}]
- "issues": [{"lesson_id", "action" ("drop" or "merge"), "reason", "merge_into"}]
Minified JSON, no prose.
