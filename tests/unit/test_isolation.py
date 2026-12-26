import pytest

from sql_pipeline.tenant_isolation import IsolationViolation, secure_query
from tests.unit.factory import TABLES


def scope(sql, org="7", rows=100):
    return secure_query(sql, TABLES, org, rows)


@pytest.mark.parametrize("sql", [
    "SELECT id FROM crm.customers; DELETE FROM crm.customers",
    "DELETE FROM crm.customers",
    "UPDATE crm.customers SET company_name = 'x'",
    "WITH x AS (DELETE FROM crm.customers RETURNING *) SELECT * FROM x",
    "SELECT * INTO copy FROM crm.customers",
    "SELECT * FROM crm.customers FOR UPDATE",
    "SELECT pg_read_file('/etc/passwd') FROM crm.customers",
    "SELECT pg_sleep(100) FROM crm.customers",
    "SELECT set_config('role', 'postgres', false) FROM crm.customers",
    "SELECT current_setting('is_superuser') FROM crm.customers",
    "SELECT current_user FROM crm.customers",
    "SELECT query_to_xml('select * from crm.customers', true, true, '') FROM crm.customers",
    "SELECT pg_catalog.pg_sleep(1) FROM crm.customers",
    "SELECT 'crm.customers'::regclass FROM crm.customers",
    "SELECT lo_import('/etc/passwd') FROM crm.customers",
    "SELECT nextval('crm.customers_id_seq') FROM crm.customers",
    "SELECT * FROM pg_catalog.pg_shadow",
    "SELECT * FROM pg_shadow",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM platform.users",
    "SELECT * FROM other_db.crm.customers",
    "SELECT * FROM dblink('x', 'select 1') AS t(a int)",
    "SELECT * FROM pg_ls_dir('/') AS f",
    "SELECT 1",
    "WITH RECURSIVE r AS (SELECT id FROM crm.customers UNION ALL SELECT id FROM r) SELECT * FROM r",
    "WITH customers AS (SELECT 1 AS id) SELECT * FROM crm.customers",
    "SELECT id FROM invoices",  # exists in two schemas
    "SELECT id FROM crm.customers LIMIT (SELECT 5)",
    "EXPLAIN SELECT * FROM crm.customers",
    "COPY crm.customers TO '/tmp/x'",
    "SET ROLE postgres",
])
def test_refused(sql):
    with pytest.raises(IsolationViolation):
        scope(sql)


@pytest.mark.parametrize("sql, tables", [
    ("SELECT id FROM crm.customers", 1),
    ("SELECT c.id FROM crm.customers c JOIN billing.invoices i ON i.customer_id = c.id", 2),
    ("SELECT id FROM crm.customers UNION ALL SELECT id FROM billing.invoices", 2),
    ("SELECT id FROM crm.customers WHERE id IN (SELECT customer_id FROM billing.invoices)", 2),
    ("WITH a AS (SELECT * FROM crm.customers) SELECT * FROM a JOIN billing.invoices i ON true", 2),
    ("SELECT (SELECT max(i.id) FROM billing.invoices i) FROM crm.customers", 2),
    ("SELECT * FROM crm.customers a, crm.customers b", 2),
])
def test_every_table_is_limited(sql, tables):
    scoped, _ = scope(sql)
    assert scoped.count("\"organization_id\" = '7'") == tables


def test_filter_on_another_organization_cannot_widen_the_scope():
    scoped, _ = scope("SELECT id FROM crm.customers WHERE organization_id = 2 OR true")
    assert "\"organization_id\" = '7'" in scoped


def test_star_returns_only_allowed_columns():
    scoped, _ = scope("SELECT * FROM crm.customers")
    assert '"company_name"' in scoped and "contact_email" not in scoped


def test_child_table_is_limited_through_its_parent():
    scoped, used = scope("SELECT body FROM tasks.task_comments")
    assert '"task_id" IN (SELECT "id" FROM "tasks"."tasks" WHERE "organization_id" = \'7\')' in scoped
    assert used == {"tasks.task_comments"}


def test_shared_table_has_no_filter():
    assert "organization_id" not in scope("SELECT name FROM ref.countries")[0]


def test_unique_table_name_without_schema_is_accepted():
    assert '"crm"."customers"' in scope("SELECT id FROM customers")[0]


def test_json_list_is_accepted():
    scoped, _ = scope("SELECT item->>'key' FROM tasks.tasks t CROSS JOIN LATERAL jsonb_array_elements(t.items) AS item")
    assert "JSONB_ARRAY_ELEMENTS(t.items)" in scoped


@pytest.mark.parametrize("sql, limit", [
    ("SELECT id FROM crm.customers", 100), ("SELECT id FROM crm.customers LIMIT 5", 5),
    ("SELECT id FROM crm.customers LIMIT 99999", 100),
    ("SELECT id FROM crm.customers UNION SELECT id FROM billing.invoices", 100)])
def test_row_limit(sql, limit):
    assert scope(sql)[0].endswith(f"LIMIT {limit}")


@pytest.mark.parametrize("org", ["1' OR '1'='1", "", "a b", "1;", "x" * 41, "1_2"])
def test_invalid_organization_id(org):
    with pytest.raises(ValueError):
        scope("SELECT id FROM crm.customers", org)


def test_text_that_looks_like_a_function_is_not_refused():
    scope("SELECT id FROM crm.customers WHERE company_name = 'version (2)'")
