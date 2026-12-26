"""PostgreSQL side of tenant isolation.

Every organization has its own login role, member of one group. The group may only read the exposed
columns, and row-level security derives the organization from the login itself (current_user), so no
query, however written, can switch to another organization.
"""
from psycopg2 import sql

import config
from database.db import active_database, data_admin_connection
from models.schemas import RelationalSchema, TableSchema

LOCK = 727275


def _policy(table: TableSchema, tables: dict[str, TableSchema], types: dict) -> sql.Composable:
    rule = table.tenant
    if rule.kind == "shared":
        return sql.SQL("true")
    if rule.kind == "column":
        return sql.SQL("{} = substring(current_user::text from {})::{}").format(
            sql.Identifier(rule.column), sql.Literal(f"^{config.ORG_ROLE_PREFIX}(.+)$"),
            sql.SQL(types[(table.key, rule.column)]))
    parent = tables[rule.parent]
    return sql.SQL("{} IN (SELECT {} FROM {} WHERE {})").format(
        sql.Identifier(rule.column), sql.Identifier(rule.parent_column),
        sql.Identifier(parent.schema, parent.name), _policy(parent, tables, types))


def _ensure_group(cur):
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (config.TENANT_GROUP,))
    if not cur.fetchone():
        cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS").format(
            sql.Identifier(config.TENANT_GROUP)))


def apply_isolation(schema: RelationalSchema) -> None:
    """(Re)creates grants and policies for the exposed tables. Safe to run again at any time."""
    tables, group = schema.by_key(), sql.Identifier(config.TENANT_GROUP)
    conn = data_admin_connection()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            _ensure_group(cur)
            _revoke_previous(cur, group)
            types = _column_types(cur, list({t.schema for t in schema.tables}))
            for name in sorted({t.schema for t in schema.tables}):
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(name), group))
            needed: dict[str, set] = {t.key: {c.name for c in t.columns} for t in schema.tables}
            for t in schema.tables:  # policies are evaluated with the rights of the reader
                if t.tenant.kind != "shared":
                    needed[t.key].add(t.tenant.column)
                if t.tenant.kind == "parent":
                    needed[t.tenant.parent].add(t.tenant.parent_column)
            for t in schema.tables:
                target = sql.Identifier(t.schema, t.name)
                cur.execute(sql.SQL("GRANT SELECT ({}) ON {} TO {}").format(
                    sql.SQL(", ").join(map(sql.Identifier, sorted(needed[t.key]))), target, group))
                if config.DB_APPLY_RLS:
                    _apply_policies(cur, target, group, _policy(t, tables, types))
    finally:
        conn.close()


def _column_types(cur, schemas):
    cur.execute("""SELECT n.nspname || '.' || c.relname, a.attname, format_type(a.atttypid, NULL)
                   FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped""", (schemas,))
    return {(table, column): dtype for table, column, dtype in cur.fetchall()}


def _revoke_previous(cur, group):
    """Columns or tables removed from the data model lose access."""
    cur.execute("""SELECT DISTINCT table_schema, table_name FROM information_schema.column_privileges
                   WHERE grantee = %s""", (config.TENANT_GROUP,))
    for schema, table in cur.fetchall():
        cur.execute("""SELECT column_name FROM information_schema.columns
                       WHERE table_schema = %s AND table_name = %s""", (schema, table))
        columns = sql.SQL(", ").join(sql.Identifier(r[0]) for r in cur.fetchall())
        target = sql.Identifier(schema, table)
        cur.execute(sql.SQL("REVOKE ALL ON {} FROM {}").format(target, group))
        cur.execute(sql.SQL("REVOKE SELECT ({}) ON {} FROM {}").format(columns, target, group))


def _apply_policies(cur, target, group, predicate):
    cur.execute(sql.SQL("DROP POLICY IF EXISTS nl2sql_tenant ON {}").format(target))
    cur.execute(sql.SQL("DROP POLICY IF EXISTS nl2sql_others ON {}").format(target))
    cur.execute(sql.SQL("CREATE POLICY nl2sql_tenant ON {} FOR SELECT TO {} USING ({})").format(target, group, predicate))
    # Other accounts that already use this database (replication, reporting...) keep their access
    others = sql.SQL("NOT pg_has_role(current_user, {}, 'usage')").format(sql.Literal(config.TENANT_GROUP))
    cur.execute(sql.SQL("CREATE POLICY nl2sql_others ON {} FOR ALL TO PUBLIC USING ({}) WITH CHECK ({})").format(
        target, others, others))
    cur.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(target))


def ensure_org_role(organization_id, timeout_ms: int) -> None:
    role = config.org_role(organization_id)
    ident, password = sql.Identifier(role), sql.Literal(config.org_secret(organization_id, "postgres"))
    conn = data_admin_connection()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            _ensure_group(cur)
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone():  # only a superuser may repeat the other attributes
                cur.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(ident, password))
            else:
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}")
                            .format(ident, password))
            cur.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(config.TENANT_GROUP), ident))
            cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(ident))
            cur.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(ident, sql.Literal(int(timeout_ms))))
            cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(active_database()["name"]), ident))
    finally:
        conn.close()


def organization_names(model) -> dict[str, str]:
    """{id: name} of the organizations found in the data."""
    if model["single_organization"]:
        return {model["single_organization"]["id"]: model["single_organization"]["name"]}
    conn = data_admin_connection()
    try:
        with conn, conn.cursor() as cur:
            return read_organizations(cur, model)
    finally:
        conn.close()


def read_organizations(cur, model) -> dict[str, str]:
    source = model["organizations"]
    if source:
        schema, table = source["table"].split(".")
        cur.execute(sql.SQL("SELECT {i}::text, coalesce({n}::text, {i}::text) FROM {t} WHERE {i} IS NOT NULL ORDER BY 1").format(
            i=sql.Identifier(source["id_column"]), n=sql.Identifier(source["name_column"]), t=sql.Identifier(schema, table)))
        rows = cur.fetchall()
    else:  # no list of organizations: the ids used in the tables
        cur.execute("""SELECT n.nspname, c.relname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
                       JOIN pg_namespace n ON n.oid = c.relnamespace WHERE a.attname = %s AND NOT a.attisdropped
                       AND c.relkind IN ('r', 'p') AND n.nspname = ANY(%s)""",
                    (model["organization_column"], list(model["schemas"])))
        ids = set()
        for schema, table in cur.fetchall():
            cur.execute(sql.SQL("SELECT DISTINCT {c}::text FROM {t} WHERE {c} IS NOT NULL").format(
                c=sql.Identifier(model["organization_column"]), t=sql.Identifier(schema, table)))
            ids |= {r[0] for r in cur.fetchall()}
        rows = [(i, f"Organization {i}") for i in sorted(ids)]
    return {i: name for i, name in rows if config.ORG_ID_PATTERN.fullmatch(i)}
