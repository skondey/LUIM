"""Run a SQL file (or a statement) against a SQLite database and print the rows.

Usage:
    python3 run_sql.py shop.db seed.sql
    python3 run_sql.py shop.db "SELECT * FROM products"

For an interactive prompt use:  python3 -m sqlite3 shop.db
"""

import sqlite3
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    db, sql = sys.argv[1], sys.argv[2]
    if sql.endswith(".sql") and Path(sql).is_file():
        sql = Path(sql).read_text(encoding="utf-8")
    con = sqlite3.connect(db)
    try:
        if sql.lstrip().upper().startswith("SELECT"):
            for row in con.execute(sql):
                print(" | ".join(str(v) for v in row))
        else:
            con.executescript(sql)
            con.commit()
            print("ok")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
