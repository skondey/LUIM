Subject: {{subject}}
Quiz: {{quiz_kind}} quiz with {{count}} questions ({{min_count}}-{{max_count}} are kept).
Allowed question types: {{types}}
Human review note: {{review_note}}

Code rule: {{code_rule}}

## Learning outcomes (cover every one with at least one question)
{{outcomes}}

## Lesson material (the only facts you may use)
{{material}}

## Citable sources
{{sources}}

## Question format (examples of the FORMAT only; do not copy their content)
Scenario multiple choice (law):
{"type":"multiple_choice","select":"single","stem":"Sam offers to sell his bike for $100. Ana replies: 'I accept if you include the lock.' Has a contract formed?","options":["Yes, Ana accepted the offer","No, Ana made a counter-offer","Yes, because the price was agreed","No, because there was no consideration"],"correct":["No, Ana made a counter-offer"],"explanation":"Acceptance must mirror the offer; adding a term is a counter-offer. Price agreement alone does not create acceptance.","learning_outcome_id":"lo-offer-acceptance","difficulty":"medium","lesson_id":"s02e01","section":"Offer and acceptance","source_id":"S2"}
Multi-select:
{"type":"multiple_choice","select":"multiple","stem":"...","options":["...","...","...","..."],"correct":["...","..."],"explanation":"...","learning_outcome_id":"...","difficulty":"easy","lesson_id":"..."}
True/false:
{"type":"true_false","stem":"...","correct":["False"],"explanation":"...","learning_outcome_id":"...","difficulty":"easy","lesson_id":"..."}
Code output (only when the material has code):
{"type":"code_output","stem":"What does this command print?","code":"docker run --rm alpine echo hi","code_language":"bash","options":["hi","alpine","nothing","an error"],"correct":["hi"],"explanation":"...","learning_outcome_id":"...","difficulty":"medium","lesson_id":"..."}
Ordering (list `options` in the CORRECT order; they are shuffled later):
{"type":"ordering","stem":"Put the steps in order.","options":["first step","second step","third step"],"explanation":"...","learning_outcome_id":"...","difficulty":"medium","lesson_id":"..."}
Short answer (rubric with keywords used for a first automatic pass):
{"type":"short_answer","stem":"...","reference_answer":"...","rubric":[{"criterion":"names the missing element","points":1,"keywords":["consideration"]}],"explanation":"...","learning_outcome_id":"...","difficulty":"hard","lesson_id":"..."}

Return {"questions": [...]} with {{count}} questions. At most one in four may be true_false; at most one short_answer. Minified JSON, no prose.
