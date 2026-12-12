-- Optional experiment for Feature 4: add indexes, then re-run collect_stats
-- so the optimizer learns they exist.
CREATE INDEX idx_orders_customer_id    ON orders(customer_id);
CREATE INDEX idx_orders_order_date     ON orders(order_date);
CREATE INDEX idx_order_items_order_id  ON order_items(order_id);
CREATE INDEX idx_order_items_product_id ON order_items(product_id);
ANALYZE;