"""Reads the relational model (tables, columns, types, keys, allowed values) from PostgreSQL.

Only metadata is read here. Tables that cannot be tied to an organization are left out.
"""
import logging
import re

import psycopg2

from models.schemas import ColumnSchema, ForeignKey, RelationalSchema, TableSchema, TenantRule
from schema.data_model import is_excluded

log = logging.getLogger("nl2sql")

TABLES_SQL = """
SELECT c.oid, n.nspname, c.relname, obj_description(c.oid, 'pg_class')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p') AND NOT c.relispartition
ORDER BY 2, 3"""

COLUMNS_SQL = """
SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = a.attrelid AND i.indisprimary AND a.attnum = ANY(i.indkey)),
       col_description(a.attrelid, a.attnum),
       ARRAY(SELECT e.enumlabel::text FROM pg_enum e WHERE e.enumtypid = a.atttypid ORDER BY e.enumsortorder)
FROM pg_attribute a WHERE a.attrelid = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attrelid, a.attnum"""

FOREIGN_KEYS_SQL = """
SELECT con.conrelid, a.attname, rn.nspname || '.' || rc.relname, ra.attname
FROM pg_constraint con
JOIN pg_class rc ON rc.oid = con.confrelid
JOIN pg_namespace rn ON rn.oid = rc.relnamespace
CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(col, ref)
JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.col
JOIN pg_attribute ra ON ra.attrelid = con.confrelid AND ra.attnum = k.ref
WHERE con.contype = 'f' AND con.conrelid = ANY(%s) ORDER BY 1, con.conname"""

CHECKS_SQL = """
SELECT con.conrelid, a.attname, pg_get_constraintdef(con.oid)
FROM pg_constraint con JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = con.conkey[1]
WHERE con.contype = 'c' AND cardinality(con.conkey) = 1 AND con.conrelid = ANY(%s)"""


def get_db_connection(host, port, dbname, user, password, **kwargs):
    return psycopg2.connect(host=host, port=port, dbname=dbname, user=user, password=password, **kwargs)


def _allowed_values(definition: str) -> list[str]:
    """CHECK (status = ANY (ARRAY['due'::..., 'pd'::...])) -> ['due', 'pd']"""
    if "ANY" not in definition or "ARRAY[" not in definition:
        return []
    return [v.replace("''", "'") for v in re.findall(r"'((?:[^']|'')*)'::", definition)]


def get_relational_schema(conn, model: dict) -> RelationalSchema:
    with conn.cursor() as cur:
        cur.execute(TABLES_SQL, (list(model["schemas"]),))
        tables = {oid: TableSchema(schema=s, name=t, comment=c) for oid, s, t, c in cur.fetchall()}
        oids = list(tables)
        cur.execute(COLUMNS_SQL, (oids,))
        for oid, name, dtype, nullable, pk, comment, enum in cur.fetchall():
            tables[oid].columns.append(ColumnSchema(name, dtype, nullable, pk, list(enum or []), comment))
        cur.execute(FOREIGN_KEYS_SQL, (oids,))
        for oid, column, ref_table, ref_column in cur.fetchall():
            tables[oid].foreign_keys.append(ForeignKey(column, ref_table, ref_column))
        cur.execute(CHECKS_SQL, (oids,))
        for oid, column, definition in cur.fetchall():
            values = _allowed_values(definition)
            if values:
                tables[oid].column(column).allowed_values = values
    return apply_data_model(RelationalSchema(list(tables.values())), model)


def apply_data_model(relational: RelationalSchema, model: dict) -> RelationalSchema:
    """Applies exclusions, manual relations and tenant rules. Deny by default."""
    known = relational.by_key()
    for relation in model["relations"]:  # replicated databases often lose their foreign keys
        source, column = relation["from"].rsplit(".", 1)
        target, ref_column = relation["to"].rsplit(".", 1)
        for key, col in ((source, column), (target, ref_column)):
            if key not in known or not known[key].column(col):
                raise ValueError(f"Data model relation refers to unknown column {key}.{col}")
        fk = ForeignKey(column, target, ref_column)
        if fk not in known[source].foreign_keys:
            known[source].foreign_keys.append(fk)

    for key in model["tables"]:
        if key not in known:
            raise ValueError(f"Data model refers to unknown table {key}")

    for table in relational.tables:
        table.tenant = _tenant_rule(table, model)

    if model["auto_parents"]:
        _link_through_parents(relational, known)

    kept = {t.key: t for t in relational.tables if t.tenant and not is_excluded(t.key, model["excluded_tables"])}
    changed = True
    while changed:  # a child without an exposed parent cannot be isolated
        orphans = [k for k, t in kept.items() if t.tenant.kind == "parent" and t.tenant.parent not in kept]
        for k in orphans:
            del kept[k]
        changed = bool(orphans)
    for key in kept:  # refuse circular parents
        seen, current = set(), key
        while kept[current].tenant.kind == "parent":
            if current in seen:
                raise ValueError(f"Circular parent rule for table {key}")
            seen.add(current)
            current = kept[current].tenant.parent

    skipped = sorted(set(known) - set(kept))
    if skipped:
        log.info("Tables not exposed (excluded or not linked to an organization): %s", ", ".join(skipped))

    for table in kept.values():
        table.hidden_columns = [c.name for c in table.columns
                                if is_excluded(f"{table.key}.{c.name}", model["excluded_columns"])]
        table.columns = [c for c in table.columns if c.name not in table.hidden_columns]
        table.foreign_keys = [f for f in table.foreign_keys if f.ref_table in kept
                              and table.column(f.column)
                              and not is_excluded(f"{f.ref_table}.{f.ref_column}", model["excluded_columns"])]
    return RelationalSchema(list(kept.values()))


def _link_through_parents(relational: RelationalSchema, known: dict) -> None:
    """A table without organization follows its foreign key to one that has it, step by step."""
    changed = True
    while changed:
        found = []
        for table in relational.tables:
            if table.tenant:
                continue
            for fk in table.foreign_keys:
                parent = known.get(fk.ref_table)
                if parent and parent.tenant and parent.tenant.kind != "shared":
                    found.append((table, TenantRule("parent", fk.column, fk.ref_table, fk.ref_column)))
                    break
        for table, rule in found:
            table.tenant = rule
        changed = bool(found)


def _tenant_rule(table: TableSchema, model: dict) -> TenantRule | None:
    override = model["tables"].get(table.key) or {}
    if model["single_organization"]:
        return TenantRule("shared")
    if override.get("shared"):
        return TenantRule("shared")
    if override.get("parent"):
        target, ref_column = override["parent"]["references"].rsplit(".", 1)
        column = override["parent"]["column"]
        if not table.column(column):
            raise ValueError(f"Unknown column {table.key}.{column} in the data model")
        return TenantRule("parent", column, target, ref_column)
    organizations = model["organizations"] or {}
    if table.key == organizations.get("table"):
        return TenantRule("column", organizations["id_column"])
    column = override.get("organization_column", model["organization_column"])
    if table.column(column):
        return TenantRule("column", column)
    if override.get("organization_column"):
        raise ValueError(f"Unknown column {table.key}.{column} in the data model")
    return None
