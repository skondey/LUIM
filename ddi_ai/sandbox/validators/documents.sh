#!/bin/sh
# Validator (documents): memo.md has the required structure. Content quality is rubric-graded.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

if [ -f memo.md ]; then
  check file_exists true "memo.md exists"
else
  check file_exists false "Create memo.md from memo_template.md"
fi

missing=""
for heading in To From Subject Summary Recommendation; do
  grep -Eq "^##[[:space:]]+$heading[[:space:]]*$" memo.md 2>/dev/null || missing="$missing $heading"
done
if [ -z "$missing" ]; then
  check headings true "All five headings are present"
else
  check headings false "Missing headings:$missing"
fi

if [ -f memo.md ] && ! grep -q TODO memo.md; then
  check no_todo true "No TODO placeholders left"
else
  check no_todo false "Replace every TODO line"
fi

words=$(wc -w < memo.md 2>/dev/null | tr -d ' ')
if [ -n "$words" ] && [ "$words" -ge 120 ]; then
  check length true "memo.md has at least 120 words"
else
  check length false "Write at least 120 words"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
