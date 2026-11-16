# Query a SQLite database

## Tasks

1. Create the database `shop.db` from `seed.sql`:
   `python3 run_sql.py shop.db seed.sql`
2. Add a product named `Desk` that costs `120`.
3. Create a view `expensive_products` with the columns `name` and `price`
   for every product that costs more than `20`, most expensive first.
4. Press "Check my work".

## Hints

1. `INSERT INTO products (name, price) VALUES ('Desk', 120);`
2. A view is a saved query: `CREATE VIEW name AS SELECT ...;`
3. `WHERE price > 20 ORDER BY price DESC`
4. Try it: `python3 run_sql.py shop.db "SELECT * FROM expensive_products"`
