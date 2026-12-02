-- Deterministic seed data. Safe to re-run.
INSERT INTO customers (id, name, email, country) VALUES
    (1, 'Ada Lovelace',   'ada@example.com',    'GB'),
    (2, 'Grace Hopper',   'grace@example.com',  'US'),
    (3, 'Alan Turing',    'alan@example.com',   'GB'),
    (4, 'Katherine Johnson', 'katherine@example.com', 'US'),
    (5, 'Linus Torvalds', 'linus@example.com',  'FI')
ON CONFLICT (email) DO NOTHING;

INSERT INTO products (id, name, category, unit_price) VALUES
    (1, 'Analytics Pro',   'subscription', 49.00),
    (2, 'Data Connector',  'add-on',       19.00),
    (3, 'Support Plan',    'service',      99.00)
ON CONFLICT (name) DO NOTHING;

INSERT INTO orders (id, customer_id, product_id, quantity, total_amount, status, ordered_at) VALUES
    (1, 1, 2, 1,  19.00, 'paid',     '2026-01-05T09:00:00Z'),
    (2, 1, 1, 2,  98.00, 'paid',     '2026-01-19T14:30:00Z'),
    (3, 2, 3, 1,  99.00, 'pending',  '2026-02-02T11:15:00Z'),
    (4, 3, 2, 3,  57.00, 'paid',     '2026-02-11T08:45:00Z'),
    (5, 4, 1, 1,  49.00, 'refunded', '2026-02-20T16:05:00Z'),
    (6, 5, 3, 2, 198.00, 'paid',     '2026-03-01T10:00:00Z'),
    (7, 2, 1, 1,  49.00, 'paid',     '2026-03-08T13:20:00Z'),
    (8, 3, 3, 1,  99.00, 'pending',  '2026-03-15T09:10:00Z')
ON CONFLICT (id) DO NOTHING;

-- Advance identity sequences past the explicit seed ids.
SELECT setval(pg_get_serial_sequence('customers', 'id'), (SELECT COALESCE(MAX(id), 1) FROM customers));
SELECT setval(pg_get_serial_sequence('products', 'id'), (SELECT COALESCE(MAX(id), 1) FROM products));
SELECT setval(pg_get_serial_sequence('orders', 'id'), (SELECT COALESCE(MAX(id), 1) FROM orders));
