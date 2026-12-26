"""Discovers the JSON structure of ONE organization by sampling its own rows.

Only key names, types and item identifiers are kept (e.g. the item keys of a task type).
Field values are never stored nor sent to the model.
"""
import re
from dataclasses import replace

from psycopg2 import sql

from models.schemas import JsonbColumnSchema, JsonbSchema, JsonKeyPath, RelationalSchema

MAX_ITEM_KEYS = 100


def _json_type(value) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "null"


def walk_json(value, prefix="", paths=None, item_key_fields=()):
    """Records {path: {"types": set, "values": set}}. Lists add "[]" to the path."""
    paths = {} if paths is None else paths
    if prefix:
        entry = paths.setdefault(prefix, {"types": set(), "values": set()})
        entry["types"].add(_json_type(value))
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else key
            walk_json(child, path, paths, item_key_fields)
            if prefix.endswith("[]") and key in item_key_fields and isinstance(child, str):
                paths[path]["values"].add(child)
    elif isinstance(value, list):
        for child in value:
            walk_json(child, f"{prefix}[]", paths, item_key_fields)
    return paths


def to_key_paths(paths) -> list[JsonKeyPath]:
    result = []
    for path, entry in sorted(paths.items()):
        types = sorted(entry["types"] - {"null"}) or ["null"]
        if types == ["object"]:
            continue  # its children are listed
        values = sorted(entry["values"]) if len(entry["values"]) <= MAX_ITEM_KEYS else []
        result.append(JsonKeyPath(path, "|".join(types), values))
    return result


CODE_COLUMN = re.compile(r"(status|state|statut|etat|type|category|categorie|priority|priorite|level|kind|channel|method|"
                         r"plan|stage|severity|role|gender|currency|unit|mode)", re.I)
MAX_CODES = 20


def discover_codes(conn, relational: RelationalSchema, organization_id, tenant_filter) -> RelationalSchema:
    """Values of code columns (status, type...) that the database does not declare, for ONE organization.

    Returns a copy: the relational schema is shared by all the organizations.
    """
    tables = []
    for table in relational.tables:
        columns = []
        for c in table.columns:
            if not c.allowed_values and CODE_COLUMN.search(c.name) and c.data_type.startswith(("text", "character")):
                with conn.cursor() as cur:
                    cur.execute(sql.SQL("SELECT DISTINCT {c}::text FROM {t} WHERE {c} IS NOT NULL AND {f} LIMIT {n}").format(
                        c=sql.Identifier(c.name), t=sql.Identifier(table.schema, table.name), n=sql.Literal(MAX_CODES + 1),
                        f=sql.SQL(tenant_filter(table, organization_id).replace("{", "{{").replace("}", "}}"))))
                    values = sorted(r[0] for r in cur.fetchall())
                if 0 < len(values) <= MAX_CODES and all(len(v) <= 40 for v in values):
                    c = replace(c, allowed_values=values)
            columns.append(c)
        tables.append(replace(table, columns=columns))
    return RelationalSchema(tables)


def discover_jsonb_schema(conn, relational: RelationalSchema, organization_id, tenant_filter, options) -> JsonbSchema:
    """`tenant_filter(table, organization_id)` returns the SQL condition limiting rows to the organization."""
    found = []
    for table in relational.tables:
        for column in table.columns:
            if column.data_type not in ("jsonb", "json"):
                continue
            query = sql.SQL("SELECT {c} FROM {t} WHERE {c} IS NOT NULL AND {f} LIMIT {n}").format(
                c=sql.Identifier(column.name), t=sql.Identifier(table.schema, table.name),
                f=sql.SQL(tenant_filter(table, organization_id).replace("{", "{{").replace("}", "}}")),
                n=sql.Literal(int(options["sample_size"])))
            paths = {}
            with conn.cursor() as cur:
                cur.execute(query)
                for (value,) in cur:
                    walk_json(value, "", paths, tuple(options["item_key_fields"]))
            found.append(JsonbColumnSchema(table.key, column.name, to_key_paths(paths)))
    return JsonbSchema(found)
