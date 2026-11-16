#!/bin/bash
# Validator (spreadsheet): summary.csv totals match the real expenses.csv (recomputed here).
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

py() {  # exit 0 when the assertion in the snippet holds
  python3 - "$1" >/dev/null 2>&1 <<'PY'
import csv, sys
from collections import defaultdict
from decimal import Decimal

def expected():
    totals = defaultdict(Decimal)
    with open("/workspace/expenses.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            totals[row["category"].strip()] += Decimal(row["amount"])
    return {k: v.quantize(Decimal("0.01")) for k, v in totals.items()}

def summary_rows():
    with open("/workspace/summary.csv", newline="", encoding="utf-8-sig") as fh:
        return list(csv.reader(fh))

exec(sys.argv[1])
PY
}

if [ -f summary.csv ]; then
  check file_exists true "summary.csv exists"
else
  check file_exists false "Create summary.csv"
fi

if py 'rows = summary_rows(); assert [c.strip().lower() for c in rows[0]] == ["category", "total"]'; then
  check header true "Header is category,total"
else
  check header false "The first row must be category,total"
fi

if py '
rows = [r for r in summary_rows()[1:] if any(c.strip() for c in r)]
got = {r[0].strip(): Decimal(r[1].strip()).quantize(Decimal("0.01")) for r in rows}
assert len(got) == len(rows) and got == expected()
'; then
  check totals true "Every category total is correct"
else
  check totals false "Totals do not match expenses.csv yet"
fi

if py '
names = [r[0].strip() for r in summary_rows()[1:] if any(c.strip() for c in r)]
assert names == sorted(names) and names
'; then
  check sorted true "Categories are sorted A to Z"
else
  check sorted false "Sort the categories A to Z"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
