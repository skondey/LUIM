#!/bin/bash
# Validator (python): word_count.py really behaves as specified.
# The behaviour checks are embedded here, so editing the learner's test file cannot fake a pass.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

if [ -f word_count.py ]; then
  check file_exists true "word_count.py exists"
else
  check file_exists false "word_count.py is missing"
fi

if python3 - >/dev/null 2>&1 <<'PY'
import sys
sys.path.insert(0, "/workspace")
from word_count import word_count
assert word_count("") == {}
assert word_count("the cat and the hat") == {"the": 2, "cat": 1, "and": 1, "hat": 1}
assert word_count("Hi, hi! HI?") == {"hi": 3}
assert word_count("Go. go, GO!") == {"go": 3}
PY
then
  check behaviour true "word_count returns the expected counts"
else
  check behaviour false "word_count does not return the expected counts yet"
fi

if python3 -m unittest -q test_word_count >/dev/null 2>&1; then
  check unit_tests true "python3 -m unittest passes"
else
  check unit_tests false "python3 -m unittest still fails"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
