-- Advanced tour: correlated subqueries, WITH RECURSIVE, ROWS/RANGE window frames,
-- and INSERT ... SELECT.

CREATE TABLE employees (
    id BIGINT PRIMARY KEY,
    manager_id BIGINT,
    name VARCHAR,
    salary BIGINT
);
INSERT INTO employees VALUES
    (1, NULL, 'ada', 200),
    (2, 1, 'bob', 150),
    (3, 1, 'cy', 170),
    (4, 2, 'dee', 110),
    (5, 2, 'eve', 90),
    (6, 3, 'fay', 120);

-- WITH RECURSIVE: organization tree with depth.
WITH RECURSIVE tree(id, name, depth) AS (
    SELECT id, name, 0 FROM employees WHERE manager_id IS NULL
    UNION ALL
    SELECT e.id, e.name, t.depth + 1
    FROM employees AS e JOIN tree AS t ON e.manager_id = t.id
)
SELECT id, name, depth FROM tree ORDER BY depth, id;

-- Correlated subquery: compare each employee with the average of their reports.
SELECT e.name,
       e.salary,
       (SELECT AVG(r.salary) FROM employees AS r WHERE r.manager_id = e.id) AS report_avg,
       EXISTS (SELECT 1 FROM employees AS r WHERE r.manager_id = e.id AND r.salary > 100) AS has_report_over_100
FROM employees AS e
ORDER BY e.id;

-- Window frames: running total and sliding 3-row average over salary order.
SELECT name, salary,
       SUM(salary) OVER (ORDER BY salary ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total,
       AVG(salary) OVER (ORDER BY salary ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS sliding_avg,
       SUM(salary) OVER (ORDER BY salary RANGE BETWEEN 20 PRECEDING AND 20 FOLLOWING) AS range_total
FROM employees
ORDER BY salary, name;

-- INSERT ... SELECT with a CTE and window function.
CREATE TABLE payroll_archive (name VARCHAR, salary BIGINT, rank_in_company BIGINT);
INSERT INTO payroll_archive
WITH ranked AS (
    SELECT name, salary,
           RANK() OVER (ORDER BY salary DESC) AS r
    FROM employees
)
SELECT name, salary, r FROM ranked WHERE r <= 3;
SELECT name, salary, rank_in_company FROM payroll_archive ORDER BY rank_in_company;
