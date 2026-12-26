"""Optional per-organization rules from resources/business_rules (excluded tables and columns)."""
from fnmatch import fnmatch

from models.schemas import RelationalSchema


def apply_business_rules(schema: RelationalSchema, rules: dict) -> RelationalSchema:
    """Removes what the organization's rules exclude, so that it is neither prompted nor queryable.

    Returns a new schema; the cached one is left as it is.
    """
    from dataclasses import replace
    excluded_tables = rules.get("excluded_tables") or []
    excluded_columns = [f"{c['table']}.{c['column']}" for c in rules.get("excluded_columns") or []]
    tables = []
    for table in schema.tables:
        if any(fnmatch(table.key, p) for p in excluded_tables):
            continue
        columns = [c for c in table.columns
                   if not any(fnmatch(f"{table.key}.{c.name}", p) for p in excluded_columns)]
        tables.append(replace(table, columns=columns))
    keys = {t.key for t in tables}
    for table in tables:
        table.foreign_keys = [f for f in table.foreign_keys if f.ref_table in keys]
    return RelationalSchema(tables)
