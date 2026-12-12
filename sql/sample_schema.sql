CREATE TABLE customers (
    id           SERIAL PRIMARY KEY,
    name         VARCHAR(100),
    city         VARCHAR(50),
    signup_date  DATE
);

CREATE TABLE products (
    id        SERIAL PRIMARY KEY,
    name      VARCHAR(100),
    category  VARCHAR(50),
    price     NUMERIC(10,2)
);

CREATE TABLE orders (
    id           SERIAL PRIMARY KEY,
    customer_id  INT REFERENCES customers(id),
    order_date   DATE,
    total        NUMERIC(12,2)
);

CREATE TABLE order_items (
    id          SERIAL PRIMARY KEY,
    order_id    INT REFERENCES orders(id),
    product_id  INT REFERENCES products(id),
    quantity    INT,
    unit_price  NUMERIC(10,2)
);