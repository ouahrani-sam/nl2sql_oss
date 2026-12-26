"""Guards LLM-generated SQL and limits every table to one organization.

1. One read-only query; only known-safe functions, casts and clauses.
2. Every table must be part of the exposed data model.
3. Each table is replaced by a subquery that returns only the allowed columns and
   only the rows of the organization. The organization id comes from the server.

PostgreSQL row-level security and the Superset role enforce the same limit independently.
"""
import re

import sqlglot
from sqlglot import exp

import config
from models.schemas import TableSchema


class IsolationViolation(Exception):
    pass


# Functions unknown to sqlglot but free of side effects
SAFE_FUNCTIONS = {
    "age", "date_part", "make_date", "make_interval", "to_char", "to_date", "to_number", "to_timestamp", "btrim",
    "jsonb_array_length", "json_array_length", "jsonb_typeof", "json_typeof", "jsonb_extract_path",
    "jsonb_extract_path_text", "json_extract_path_text", "percentile_cont", "percentile_disc", "div", "cardinality",
    "array_length", "split_part", "date_bin", "isfinite", "justify_days", "justify_hours", "justify_interval",
    "width_bucket", "initcap", "strpos", "left", "right", "bool_and", "bool_or", "every", "num_nonnulls",
}
TABLE_FUNCTIONS = {"jsonb_array_elements", "jsonb_array_elements_text", "json_array_elements",
                   "json_array_elements_text", "jsonb_each", "jsonb_each_text", "json_each", "json_each_text",
                   "jsonb_object_keys", "json_object_keys", "generate_series"}
FORBIDDEN_NODES = tuple(getattr(exp, n) for n in (
    "Insert", "Update", "Delete", "Drop", "Alter", "Create", "TruncateTable", "Grant", "Revoke", "Merge", "Command",
    "Into", "Lock", "Copy", "Set", "Pragma", "Use", "Transaction", "Commit", "Rollback", "Parameter", "Placeholder",
    "ObjectIdentifier", "PseudoType", "CurrentUser", "SessionUser", "CurrentRole", "Block",
    "SessionParameter", "TableSample") if hasattr(exp, n))
# Checked on the final text too, whatever name the parser gives to a function
FORBIDDEN_CALL = re.compile(
    r"\b(pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|(?:query|table|schema|database|cursor)_to_\w+|"
    r"nextval|setval|currval|lastval|txid_\w+|inet_\w+|version|current_database|has_\w+_privilege)\s*\(", re.I)


def _name(identifier: exp.Identifier) -> str:
    return identifier.this if identifier.quoted else identifier.this.lower()


def parse_single(raw_sql: str) -> exp.Expression:
    try:
        statements = [s for s in sqlglot.parse(raw_sql, dialect="postgres") if s is not None]
    except sqlglot.errors.SqlglotError as error:
        raise IsolationViolation(f"SQL failed to parse: {error}") from None
    if len(statements) != 1:
        raise IsolationViolation("Exactly one SQL statement is allowed")
    ast = statements[0]
    if not isinstance(ast, (exp.Select, exp.SetOperation)):
        raise IsolationViolation("Only SELECT queries are allowed")
    for node in ast.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise IsolationViolation(f"Forbidden operation: {type(node).__name__}")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise IsolationViolation("Recursive queries are not allowed")
        if isinstance(node, exp.Anonymous) and str(node.name).lower() not in SAFE_FUNCTIONS | TABLE_FUNCTIONS:
            raise IsolationViolation(f"Function is not allowed: {node.name}")
        if isinstance(node, exp.Dot) and node.find(exp.Func):
            raise IsolationViolation("Schema-qualified functions are not allowed")
        if isinstance(node, exp.DataType) and node.this == exp.DataType.Type.USERDEFINED:
            raise IsolationViolation("Casting to this type is not allowed")
    return ast


def _visible_ctes(table: exp.Table) -> set:
    visible, child = set(), table
    while child.parent is not None:
        parent = child.parent
        if isinstance(parent, exp.With):
            # inside a CTE body only the CTEs defined earlier are visible
            index = next(i for i, c in enumerate(parent.expressions) if c is child)
            visible |= {c.alias.lower() for c in parent.expressions[:index]}
            child = parent.parent
            continue
        for value in parent.args.values():
            if isinstance(value, exp.With) and value is not child:
                visible |= {c.alias.lower() for c in value.expressions}
        child = parent
    return visible


def resolve_table(table: exp.Table, tables: dict[str, TableSchema]) -> TableSchema:
    """Finds the exposed table. The schema may be left out when the name is unique."""
    name = _name(table.this)
    if table.args.get("catalog"):
        raise IsolationViolation("Cross-database references are not allowed")
    if table.args.get("db"):
        key = f"{_name(table.args['db'])}.{name}"
        if key in tables:
            return tables[key]
        raise IsolationViolation(f"Unknown table '{key}'. Use only the tables listed in the schema")
    matches = [t for t in tables.values() if t.name == name]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise IsolationViolation(f"Table '{name}' exists in several schemas; write one of: "
                                 + ", ".join(t.key for t in matches))
    raise IsolationViolation(f"Unknown table '{name}'. Use only the tables listed in the schema")


def physical_tables(ast: exp.Expression, tables: dict[str, TableSchema]) -> list[tuple[exp.Table, TableSchema]]:
    found = []
    for table in ast.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            function = table.this
            name = str(function.name).lower() if isinstance(function, exp.Anonymous) else function.key
            if name not in TABLE_FUNCTIONS and not isinstance(function, (exp.GenerateSeries, exp.ExplodingGenerateSeries)):
                raise IsolationViolation(f"Table function is not allowed: {name}")
            continue
        if not table.args.get("db") and _name(table.this).lower() in _visible_ctes(table):
            continue
        found.append((table, resolve_table(table, tables)))
    return found


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def tenant_filter(table: TableSchema, organization_id, tables: dict[str, TableSchema]) -> str:
    """SQL condition limiting `table` to one organization. The id is validated, then quoted."""
    org = config.check_org_id(organization_id)
    rule = table.tenant
    if rule.kind == "shared":
        return "TRUE"
    if rule.kind == "column":
        return f"{_quote(rule.column)} = '{org}'"
    parent = tables[rule.parent]
    return (f"{_quote(rule.column)} IN (SELECT {_quote(rule.parent_column)} FROM {_quote(parent.schema)}."
            f"{_quote(parent.name)} WHERE {tenant_filter(parent, org, tables)})")


def secure_query(raw_sql: str, tables: dict[str, TableSchema], organization_id, max_rows: int, all_tables=None):
    """Returns (scoped_sql, names of the tables used). `all_tables` also holds parents hidden by business rules."""
    ast = parse_single(raw_sql)
    names = {t.name for t in tables.values()}
    if any(c.alias.lower() in names for c in ast.find_all(exp.CTE)):
        raise IsolationViolation("A CTE may not reuse the name of a table")
    found = physical_tables(ast, tables)
    if not found:
        raise IsolationViolation("The query does not read any table")
    for node, table in found:
        scoped = sqlglot.parse_one(
            f"SELECT {', '.join(_quote(c.name) for c in table.columns)} "
            f"FROM {_quote(table.schema)}.{_quote(table.name)} WHERE {tenant_filter(table, organization_id, all_tables or tables)}",
            dialect="postgres")
        alias = node.args.get("alias") or exp.TableAlias(this=node.this.copy())
        node.replace(exp.Subquery(this=scoped, alias=alias.copy(), joins=node.args.get("joins")))
    for column in ast.find_all(exp.Column):
        column.set("db", None)
        column.set("catalog", None)
    limit = ast.args.get("limit")
    try:
        current = int(limit.expression.this) if limit else None
    except (AttributeError, TypeError, ValueError):
        raise IsolationViolation("LIMIT must be a plain number") from None
    if current is None or current > max_rows:
        ast = ast.limit(max_rows, copy=False)
    result = ast.sql(dialect="postgres", comments=False)
    without_strings = re.sub(r"'(?:[^']|'')*'", "''", result)
    if match := FORBIDDEN_CALL.search(without_strings):
        raise IsolationViolation(f"Function is not allowed: {match.group(1)}")
    return result, {t.key for _, t in found}
