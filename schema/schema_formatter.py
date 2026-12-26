"""Writes the complete data model of an organization as text for the prompt. Nothing is trimmed."""
import re

from models.schemas import JsonbSchema, RelationalSchema
from schema.joins import indirect_routes


def _identifier(name: str) -> str:
    return name if re.fullmatch(r"[a-z_][a-z0-9_]*", name) else '"' + name.replace('"', '""') + '"'


def build_schema_text(relational: RelationalSchema, jsonb: JsonbSchema) -> str:
    json_columns = {(c.table, c.column): c for c in jsonb.columns}
    lines = []
    for table in relational.tables:
        lines.append(f"\nTable {_identifier(table.schema)}.{_identifier(table.name)}"
                     + (f"  -- {table.comment}" if table.comment else ""))
        for col in table.columns:
            text = f"  {_identifier(col.name)} {col.data_type}"
            text += " PRIMARY KEY" if col.primary_key else ("" if col.nullable else " NOT NULL")
            if col.allowed_values:
                text += " (one of: " + ", ".join(f"'{v}'" for v in col.allowed_values) + ")"
            if col.comment:
                text += f"  -- {col.comment}"
            lines.append(text)
            if (table.key, col.name) in json_columns:
                lines.extend(_json_lines(table, col.name, json_columns[(table.key, col.name)]))
        for fk in table.foreign_keys:
            lines.append(f"  JOIN KEY: {table.name}.{fk.column} = {fk.ref_table}.{fk.ref_column}")
    routes = indirect_routes(relational)
    if routes:
        lines.append("\nINDIRECT JOIN ROUTES (these tables have no direct link; join every table on the way):")
        lines.extend(f"  {route}" for route in routes)
    return "\n".join(lines).strip()


def _item_example(table, column, info):
    """A query to copy for lists of {key, value} items, with an item that really exists."""
    fields = {kp.path[3:]: kp for kp in info.key_paths if kp.path.startswith("[].")}
    key = next((f for f, kp in fields.items() if kp.values and "." not in f), None)
    value = next((f for f, kp in fields.items() if "number" in kp.value_type), None)
    if not key or not value:
        return []
    items = ", ".join(fields[key].values)
    return [f"    Each of these is a value recorded in {column}: {items}. To use one of them, for example "
            f"{fields[key].values[-1]}: SELECT avg((item->>'{value}')::numeric) AS average FROM {table.key} x "
            f"CROSS JOIN LATERAL jsonb_array_elements(x.{column}) AS item "
            f"WHERE item->>'{key}' = '{fields[key].values[-1]}'"]


def _json_lines(table, column, info):
    if not info.key_paths:
        return ["    (JSON is empty for this organization)"]
    lines = []
    for kp in info.key_paths:
        line = f"    JSON {kp.path}: {kp.value_type}"
        if kp.values:
            line += " (one of: " + ", ".join(f"'{v}'" for v in kp.values) + ")"
        lines.append(line)
    lists = [kp.path for kp in info.key_paths if "array" in kp.value_type and "[]" not in kp.path]
    for path in lists:
        source = f"{table.name}.{column}" + "".join(f"->'{p}'" for p in path.split("."))
        if any(kp.path.startswith(f"{path}[].") for kp in info.key_paths):
            lines.append(f"    LIST {path}: add CROSS JOIN LATERAL jsonb_array_elements({source}) AS item, "
                         "then read item->>'field'")
        else:
            lines.append(f"    LIST {path}: add CROSS JOIN LATERAL jsonb_array_elements_text({source}) AS item; "
                         "item is the value itself")
    if any(kp.path.startswith("[]") for kp in info.key_paths):
        lines.append(f"    LIST {column}: add CROSS JOIN LATERAL jsonb_array_elements({table.name}.{column}) AS item, "
                     "then read item->>'field'")
        lines.extend(_item_example(table, column, info))
    return lines
