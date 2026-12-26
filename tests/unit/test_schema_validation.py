import pytest
import sqlglot

from sql_pipeline.schema_validation import SchemaValidationError, validate_schema_references
from models.schemas import ForeignKey, RelationalSchema
from schema.joins import indirect_routes
from tests.unit.factory import JSONB, SCHEMA, table

ITEMS = "FROM tasks.tasks t CROSS JOIN LATERAL jsonb_array_elements(t.items) AS item"


def check(sql):
    return validate_schema_references(sqlglot.parse_one(sql, dialect="postgres"), SCHEMA, JSONB)


@pytest.mark.parametrize("sql", [
    "SELECT x.n FROM (SELECT count(*) AS n FROM billing.invoices) x",
    "SELECT date_trunc('month', issued_date) AS m, count(*) FROM billing.invoices GROUP BY m ORDER BY m",
    "WITH a AS (SELECT customer_id, sum(amount_cents) AS total FROM billing.invoices GROUP BY 1) "
    "SELECT c.company_name, a.total FROM a JOIN crm.customers c ON c.id = a.customer_id",
    "SELECT c.id FROM crm.customers c WHERE EXISTS (SELECT 1 FROM billing.invoices i WHERE i.customer_id = c.id)",
    "SELECT metadata->'specs'->>'tier' FROM crm.customers",
    "SELECT c.metadata#>>'{specs,tier}' FROM crm.customers c",
    f"SELECT avg((item->>'value')::numeric) {ITEMS} WHERE item->>'key' = 'pressure'",
    "SELECT i.value->>'key' FROM tasks.tasks t, jsonb_array_elements(t.items) AS i",
    "SELECT e->>'label' FROM tasks.tasks, jsonb_array_elements(items) AS x(e)",
    "SELECT items->0->>'label' FROM tasks.tasks",
    "SELECT ID, Company_Name FROM crm.customers",
])
def test_accepted(sql):
    assert check(sql)


def test_wrong_join_is_answered_with_the_right_route():
    schema = RelationalSchema([
        table("b.invoices", {"id": "integer", "sub_id": "integer"}, fks=[ForeignKey("sub_id", "b.subs", "id")]),
        table("b.subs", {"id": "integer", "customer_id": "integer"}, fks=[ForeignKey("customer_id", "c.customers", "id")]),
        table("c.customers", {"id": "integer"})])
    route = "b.invoices.sub_id = b.subs.id AND b.subs.customer_id = c.customers.id"
    assert indirect_routes(schema) == [f"b.invoices to c.customers: {route}"]
    query = "SELECT c.id FROM b.invoices i JOIN c.customers c ON i.customer_id = c.id"
    with pytest.raises(SchemaValidationError, match=route.replace(".", r"\.")):
        validate_schema_references(sqlglot.parse_one(query, dialect="postgres"), schema)


@pytest.mark.parametrize("sql, hint", [
    ("SELECT compny_name FROM crm.customers", "company_name"),
    ("SELECT c.amount FROM crm.customers c", "amount"),
    ("SELECT c.id FROM crm.customers c WHERE EXISTS (SELECT 1 FROM billing.invoices i WHERE i.client = c.id)", "client"),
    ("SELECT metadata->>'regoin' FROM crm.customers", "region"),
    ("SELECT metadata->'specs'->>'nope' FROM crm.customers", "specs.nope"),
    (f"SELECT item->>'valeur' {ITEMS}", "valeur"),
    ("SELECT i.value->>'nope' FROM tasks.tasks t, jsonb_array_elements(t.items) AS i", "nope"),
])
def test_refused_with_a_useful_message(sql, hint):
    with pytest.raises(SchemaValidationError, match=hint.replace(".", r"\.")):
        check(sql)
