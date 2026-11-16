#!/bin/bash
# Validator (sql): shop.db, the Desk row and the expensive_products view, checked with sqlite3.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

q() {  # run one python snippet against shop.db, exit 0 when its assertion holds
  python3 - "$1" >/dev/null 2>&1 <<'PY'
import sqlite3, sys
con = sqlite3.connect("file:/workspace/shop.db?mode=ro", uri=True)
exec(sys.argv[1])
PY
}

if [ -f shop.db ] && q 'assert con.execute("SELECT count(*) FROM products").fetchone()[0] >= 4'; then
  check database true "shop.db has the products table"
else
  check database false "Create shop.db from seed.sql"
fi

if q 'assert con.execute("SELECT count(*) FROM products WHERE name = ? AND abs(price - 120) < 0.001", ("Desk",)).fetchone()[0] == 1'; then
  check desk_added true "Desk costs 120"
else
  check desk_added false "Insert a product Desk with price 120"
fi

if q 'assert con.execute("SELECT count(*) FROM sqlite_master WHERE type = ? AND name = ?", ("view", "expensive_products")).fetchone()[0] == 1'; then
  check view_exists true "View expensive_products exists"
else
  check view_exists false "Create the view expensive_products"
fi

if q '
got = con.execute("SELECT name, price FROM expensive_products").fetchall()
want = con.execute("SELECT name, price FROM products WHERE price > 20 ORDER BY price DESC").fetchall()
assert got == want and len(want) > 0
'; then
  check view_rows true "expensive_products returns the right rows in order"
else
  check view_rows false "expensive_products should list name, price for price > 20, most expensive first"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
