#!/bin/sh
# Reference solution (sql): must pass validators/sql.sh.
set -e
cd /workspace
python3 run_sql.py shop.db seed.sql
python3 run_sql.py shop.db "INSERT INTO products (name, price) VALUES ('Desk', 120);"
python3 run_sql.py shop.db "CREATE VIEW expensive_products AS SELECT name, price FROM products WHERE price > 20 ORDER BY price DESC;"
