-- A small end-to-end tour for `./duckblood examples/demo.sql`.
CREATE TABLE departments (id BIGINT PRIMARY KEY, name VARCHAR NOT NULL);
CREATE TABLE employees (
    id BIGINT PRIMARY KEY,
    name VARCHAR NOT NULL,
    dept_id BIGINT,
    salary DOUBLE,
    active BOOLEAN
);

INSERT INTO departments VALUES (1, 'Engineering'), (2, 'Sales'), (3, 'Research');
INSERT INTO employees VALUES
    (1, 'Ada', 1, 145000.0, true),
    (2, 'Grace', 1, 152000.0, true),
    (3, 'Linus', 1, 138000.0, false),
    (4, 'Marie', 2, 99000.0, true),
    (5, 'Niels', 3, 120000.0, true),
    (6, 'Katherine', 2, 105000.0, true),
    (7, 'Contractor', NULL, NULL, false);

SELECT id, name, salary
FROM employees
WHERE active AND salary IS NOT NULL
ORDER BY salary DESC
LIMIT 3;

SELECT d.name AS department,
       COUNT(e.id) AS headcount,
       SUM(e.salary) AS payroll,
       ROUND(AVG(e.salary)) AS avg_salary
FROM departments AS d
LEFT JOIN employees AS e ON d.id = e.dept_id
GROUP BY d.name
HAVING COUNT(e.id) > 0
ORDER BY payroll DESC;

SELECT name,
       CASE
           WHEN salary IS NULL THEN 'unpaid'
           WHEN salary >= 140000.0 THEN 'senior'
           WHEN salary >= 110000.0 THEN 'mid'
           ELSE 'standard'
       END AS band
FROM employees
ORDER BY band, name;

EXPLAIN
SELECT e.name
FROM employees AS e
JOIN departments AS d ON e.dept_id = d.id
WHERE e.salary > 100000.0 AND d.name = 'Engineering'
ORDER BY e.salary DESC;

UPDATE employees SET salary = salary * 1.05 WHERE dept_id = 1 AND active;
DELETE FROM employees WHERE active = false;

SELECT name, salary FROM employees ORDER BY id;
