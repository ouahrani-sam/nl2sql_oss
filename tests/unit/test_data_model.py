import copy

import pytest

from llm.prompt_builder import build_base, build_sql_prompt
from models.schemas import ColumnSchema, JsonbColumnSchema, JsonbSchema, RelationalSchema, TableSchema
from schema.data_model import DEFAULTS, load_data_model
from schema.introspection import _allowed_values, apply_data_model
from schema.jsonb_discovery import to_key_paths, walk_json
from schema.schema_formatter import build_schema_text
from sql_pipeline.business_rules import apply_business_rules
from tests.unit.factory import JSONB, SCHEMA


def raw(key, *columns):
    schema, name = key.split(".")
    return TableSchema(schema, name, [ColumnSchema(c, "integer") for c in columns])


def apply(found, /, **model):
    return apply_data_model(RelationalSchema(found), {**copy.deepcopy(DEFAULTS), **model}).by_key()


def test_table_without_organization_is_not_exposed():
    assert list(apply([raw("a.x", "id", "organization_id"), raw("a.y", "id")])) == ["a.x"]


def test_child_of_an_unexposed_parent_is_not_exposed():
    tables = [raw("a.p", "id"), raw("a.c", "id", "p_id")]
    assert not apply(tables, tables={"a.c": {"parent": {"column": "p_id", "references": "a.p.id"}}})


def test_excluded_columns_and_tables():
    tables = apply([raw("a.x", "id", "organization_id", "password_hash"), raw("a.z", "organization_id")],
                   excluded_columns=["*.password*"], excluded_tables=["a.z"])
    assert [c.name for c in tables["a.x"].columns] == ["id", "organization_id"] and "a.z" not in tables


def test_manual_relation_replaces_a_lost_foreign_key():
    tables = apply([raw("a.x", "id", "organization_id"), raw("a.y", "x_id", "organization_id")],
                   relations=[{"from": "a.y.x_id", "to": "a.x.id"}])
    assert tables["a.y"].foreign_keys[0].ref_table == "a.x"


@pytest.mark.parametrize("model", [
    {"tables": {"a.typo": {"shared": True}}}, {"relations": [{"from": "a.x.nope", "to": "a.x.id"}]},
    {"tables": {"a.x": {"organization_column": "nope"}}}])
def test_mistakes_in_the_data_model_are_reported(model):
    with pytest.raises(ValueError):
        apply([raw("a.x", "id", "organization_id")], **model)


def test_delivered_data_model_is_valid():
    assert "tasks" in load_data_model("demo/data_model.yaml")["schemas"]
    assert load_data_model("resources/data_model.yaml")["auto_parents"]


def test_json_lists_are_described():
    paths = walk_json([{"key": "temperature", "value": 20}, {"key": "photo", "value": "secret.jpg"}], item_key_fields=("key",))
    found = {p.path: p for p in to_key_paths(paths)}
    assert found["[].key"].values == ["photo", "temperature"]
    assert found["[].value"].value_type == "number|string" and found["[].value"].values == []


def test_nested_json():
    assert {p.path for p in to_key_paths(walk_json({"a": {"b": 1}, "list": [{"c": [1]}]}))} == {"a.b", "list", "list[].c", "list[].c[]"}


def test_check_constraint_values():
    assert _allowed_values("CHECK (((s)::text = ANY ((ARRAY['due'::character varying, 'it''s'::character varying])::text[])))") == ["due", "it's"]
    assert _allowed_values("CHECK ((amount >= 0))") == []


def test_whole_schema_is_in_the_prompt():
    text = build_schema_text(SCHEMA, JSONB)
    for table in SCHEMA.tables:
        assert f"Table {table.key}" in text
        assert all(f"  {c.name} " in text for c in table.columns)
    assert "'pressure', 'temperature'" in text and "jsonb_array_elements(tasks.items)" in text
    prompt = build_sql_prompt(build_base(text, {"notes": ["n"]}), "braces {schema_text} stay", [{"sql": "SELECT x", "error": "bad"}])
    assert text in prompt and "braces {schema_text} stay" in prompt and "bad" in prompt


def test_list_of_plain_values_has_its_own_hint():
    jsonb = JsonbSchema([JsonbColumnSchema("crm.customers", "metadata", to_key_paths(walk_json({"tags": ["a"], "sites": [{"n": 1}]})))])
    text = build_schema_text(SCHEMA, jsonb)
    assert "jsonb_array_elements_text(customers.metadata->'tags')" in text
    assert "jsonb_array_elements(customers.metadata->'sites')" in text


def test_business_rules_remove_tables_without_changing_the_shared_schema():
    result = apply_business_rules(SCHEMA, {"excluded_tables": ["crm.*"], "excluded_columns": [{"table": "tasks.tasks", "column": "items"}]})
    assert "crm.customers" not in result.by_key() and result.by_key()["billing.invoices"].foreign_keys == []
    assert SCHEMA.by_key()["billing.invoices"].foreign_keys and SCHEMA.by_key()["tasks.tasks"].column("items")
