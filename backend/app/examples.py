"""Ready-made queries for the front end (one click fills the editor)."""

_BASE = ("SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue FROM {tables} "
         "WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id "
         "AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01' "
         "GROUP BY c.name ORDER BY revenue DESC LIMIT 10")

EXAMPLES = [
    {"id": "bad-order", "title": "Badly written FROM order (4 tables)",
     "description": "The tables are listed in the worst possible order. The optimizer has to repair it.",
     "sql": _BASE.format(tables="order_items oi, customers c, orders o, products p")},
    {"id": "good-order", "title": "Well written FROM order (4 tables)",
     "description": "Same query, already in a good order. The optimizer should not make it worse.",
     "sql": _BASE.format(tables="customers c, orders o, order_items oi, products p")},
    {"id": "two-tables", "title": "Orders per city (2 tables)",
     "description": "A small join with a date filter and a GROUP BY.",
     "sql": ("SELECT c.city, COUNT(*) AS n FROM customers c, orders o "
             "WHERE c.id = o.customer_id AND o.order_date >= DATE '2024-12-01' GROUP BY c.city")},
    {"id": "one-customer", "title": "One customer's orders (index lookup)",
     "description": "Very selective filter on the primary key. Shows index scans and index nested loop joins.",
     "sql": ("SELECT o.id, o.total, oi.quantity FROM customers c, orders o, order_items oi "
             "WHERE c.id = o.customer_id AND o.id = oi.order_id AND c.id = 42")},
    {"id": "single-table", "title": "Single table filter",
     "description": "No join, only a filter, a sort and a limit.",
     "sql": "SELECT o.id, o.total FROM orders o WHERE o.total > 900 ORDER BY o.total DESC LIMIT 5"},
]