from models.schemas import (ColumnSchema, ForeignKey, JsonbColumnSchema, JsonbSchema, JsonKeyPath, RelationalSchema,
                            TableSchema, TenantRule)


def table(key, columns, tenant=None, fks=()):
    schema, name = key.split(".")
    cols = [ColumnSchema(c, t, primary_key=c == "id") for c, t in columns.items()]
    return TableSchema(schema, name, cols, list(fks), tenant=tenant or TenantRule("column", "organization_id"))


SCHEMA = RelationalSchema([
    table("crm.customers", {"id": "integer", "organization_id": "integer", "company_name": "text", "metadata": "jsonb"}),
    table("billing.invoices", {"id": "integer", "organization_id": "integer", "customer_id": "integer",
                               "amount_cents": "integer", "issued_date": "date", "status": "text"},
          fks=[ForeignKey("customer_id", "crm.customers", "id")]),
    table("tasks.tasks", {"id": "integer", "organization_id": "integer", "created_at": "timestamp", "items": "jsonb"}),
    table("tasks.task_comments", {"id": "integer", "task_id": "integer", "body": "text"},
          TenantRule("parent", "task_id", "tasks.tasks", "id")),
    table("ref.countries", {"id": "integer", "name": "text"}, TenantRule("shared")),
    table("archive.invoices", {"id": "integer", "organization_id": "integer"}),
])
TABLES = SCHEMA.by_key()
JSONB = JsonbSchema([
    JsonbColumnSchema("crm.customers", "metadata", [JsonKeyPath("specs.tier", "string"), JsonKeyPath("region", "string")]),
    JsonbColumnSchema("tasks.tasks", "items", [
        JsonKeyPath("[].key", "string", ["pressure", "temperature"]), JsonKeyPath("[].label", "string"),
        JsonKeyPath("[].value", "number|string")]),
])
