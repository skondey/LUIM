CREATE TABLE products (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE,
    price REAL NOT NULL
);

INSERT INTO products (name, price) VALUES
    ('Pen', 1.50),
    ('Notebook', 4.00),
    ('Backpack', 35.00),
    ('Lamp', 22.50);
