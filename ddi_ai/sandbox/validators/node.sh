#!/bin/bash
# Validator (node): slugify.js really behaves as specified and the test suite passes.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

if [ -f slugify.js ]; then
  check file_exists true "slugify.js exists"
else
  check file_exists false "slugify.js is missing"
fi

if node -e '
const assert = require("node:assert/strict");
const { slugify } = require("/workspace/slugify.js");
assert.equal(slugify("Hello, World!"), "hello-world");
assert.equal(slugify("  Many   spaces here  "), "many-spaces-here");
assert.equal(slugify("C++ & Node.js 22"), "c-node-js-22");
assert.equal(slugify(""), "");
' >/dev/null 2>&1; then
  check behaviour true "slugify returns the expected slugs"
else
  check behaviour false "slugify does not return the expected slugs yet"
fi

if node --test >/dev/null 2>&1; then
  check unit_tests true "node --test passes"
else
  check unit_tests false "node --test still fails"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
