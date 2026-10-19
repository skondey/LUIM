#!/bin/sh
# Reference solution (spreadsheet): must pass validators/spreadsheet.sh.
set -e
cd /workspace
python3 - <<'PY'
import csv
from collections import defaultdict
from decimal import Decimal

totals = defaultdict(Decimal)
with open("expenses.csv", newline="", encoding="utf-8") as fh:
    for row in csv.DictReader(fh):
        totals[row["category"]] += Decimal(row["amount"])
with open("summary.csv", "w", newline="", encoding="utf-8") as fh:
    writer = csv.writer(fh)
    writer.writerow(["category", "total"])
    for category in sorted(totals):
        writer.writerow([category, f"{totals[category]:.2f}"])
PY
