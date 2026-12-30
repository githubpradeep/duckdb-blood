-- Analytics tour for the SQL features added in the second pass:
-- CTEs, derived tables, window functions, subqueries, set operations and composite constraints.

CREATE TABLE orders (
    order_id BIGINT,
    customer VARCHAR,
    region VARCHAR,
    amount BIGINT,
    PRIMARY KEY (order_id),
    UNIQUE (customer, order_id)
);
INSERT INTO orders VALUES
    (1, 'ann', 'east', 100),
    (2, 'bob', 'east', 150),
    (3, 'ann', 'east', 50),
    (4, 'cy', 'west', 200),
    (5, 'dee', 'west', 80),
    (6, 'eve', 'north', 120);

-- CTE + window ranking + top customer per region.
WITH totals AS (
    SELECT customer, region, SUM(amount) AS total
    FROM orders
    GROUP BY customer, region
), ranked AS (
    SELECT customer, region, total,
           ROW_NUMBER() OVER (PARTITION BY region ORDER BY total DESC, customer) AS rn,
           SUM(total) OVER (PARTITION BY region) AS region_total
    FROM totals
)
SELECT region, customer, total, region_total
FROM ranked
WHERE rn = 1
ORDER BY region_total DESC;

-- Subquery in HAVING plus running window aggregate.
SELECT order_id, customer, amount,
       SUM(amount) OVER (PARTITION BY region ORDER BY amount, order_id) AS running_region
FROM orders
WHERE amount > (SELECT AVG(amount) FROM orders)
ORDER BY order_id;

-- Derived table + set operation.
SELECT customer AS label, total AS value
FROM (SELECT customer, SUM(amount) AS total FROM orders GROUP BY customer) AS c
WHERE total >= 150
UNION
SELECT 'all', SUM(amount) FROM orders
ORDER BY value DESC;

-- Composite UNIQUE (customer, order_id) and PRIMARY KEY (order_id) are enforced.
CREATE TABLE regions (code VARCHAR, weight BIGINT, PRIMARY KEY (code));
INSERT INTO regions VALUES ('east', 1), ('west', 2), ('north', 3);
SELECT o.region, COUNT(*) AS orders, SUM(o.amount) AS amount, r.weight
FROM orders AS o
JOIN regions AS r ON o.region = r.code
GROUP BY o.region, r.weight
ORDER BY amount DESC;
