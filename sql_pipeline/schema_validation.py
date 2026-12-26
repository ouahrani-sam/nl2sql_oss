"""Checks every column and JSON key against the data model, scope by scope.

The messages name the valid alternatives because they are sent back to the model for correction.
Whatever cannot be decided here is still checked by PostgreSQL during cost estimation, before execution.
"""
from difflib import get_close_matches

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from models.schemas import JsonbSchema, RelationalSchema, TableSchema
from schema.joins import route_between
from sql_pipeline.tenant_isolation import _name, _visible_ctes, resolve_table

ARRAY_FUNCTIONS = {"jsonb_array_elements", "json_array_elements", "jsonb_array_elements_text",
                   "json_array_elements_text"}


class SchemaValidationError(Exception):
    pass


def _suggest(name, options):
    close = get_close_matches(name, options, n=3, cutoff=0.5)
    return f"Did you mean: {', '.join(close)}?" if close else f"Available: {', '.join(sorted(options))}"


def _physical_sources(scope, tables) -> tuple[dict[str, TableSchema], bool]:
    """({alias: table}, True when every source of the scope is a real table)."""
    physical, complete = {}, True
    for alias, source in scope.sources.items():
        if (isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier)
                and not (not source.args.get("db") and _name(source.this).lower() in _visible_ctes(source))):
            physical[alias.lower()] = resolve_table(source, tables)
        else:
            complete = False
    if scope.expression.find(exp.Lateral) or any(
            not isinstance(t.this, exp.Identifier) for t in scope.expression.find_all(exp.Table)):
        complete = False
    return physical, complete


def validate_schema_references(ast: exp.Expression, schema: RelationalSchema, jsonb: JsonbSchema | None = None) -> bool:
    tables = schema.by_key()
    inherited: dict[str, TableSchema] = {}
    scopes = traverse_scope(ast)
    for scope in scopes:  # aliases of outer queries are visible in correlated subqueries
        inherited.update(_physical_sources(scope, tables)[0])
    for scope in scopes:
        physical, complete = _physical_sources(scope, tables)
        aliases = {p.alias.lower() for p in getattr(scope.expression, "selects", []) if isinstance(p, exp.Alias)}
        for column in scope.columns:
            if isinstance(column.this, exp.Star):
                continue
            name, ref = _name(column.this), column.table.lower()
            if ref:
                table = physical.get(ref) or (inherited.get(ref) if ref not in {s.lower() for s in scope.sources} else None)
                if table and not table.column(name):
                    raise SchemaValidationError(f"Column '{name}' does not exist on table {table.key}. "
                                                + _suggest(name, [c.name for c in table.columns])
                                                + _join_advice(column, table, inherited, schema))
            elif complete and physical and scope.is_root and name not in aliases:
                if not any(t.column(name) for t in physical.values()):
                    options = [c.name for t in physical.values() for c in t.columns]
                    raise SchemaValidationError(f"Column '{name}' does not exist on {', '.join(t.key for t in physical.values())}. "
                                                + _suggest(name, options))
    if jsonb is not None:
        _validate_json_keys(ast, jsonb, inherited)
    return True


def _join_advice(column, table, used: dict[str, TableSchema], schema) -> str:
    """The right route, when the wrong column was used to join another table."""
    comparison = column.parent
    if not isinstance(comparison, exp.EQ):
        return ""
    other = comparison.expression if comparison.this is column else comparison.this
    target = used.get(other.table.lower()) if isinstance(other, exp.Column) else None
    route = route_between(schema, table.key, target.key) if target and target.key != table.key else None
    return f" To join {table.key} with {target.key} use: {' AND '.join(route)}" if route else ""


def _keys(expression) -> list[str] | None:
    """Keys of one JSON step, or None when they are not constant."""
    if isinstance(expression, exp.JSONPath):
        keys = []
        for part in expression.expressions:
            if isinstance(part, exp.JSONPathRoot):
                continue
            if isinstance(part, exp.JSONPathKey) and isinstance(part.this, str):
                keys.append(part.this)
            elif isinstance(part, exp.JSONPathSubscript):
                keys.append("[]")
            else:
                return None
        return keys
    if isinstance(expression, exp.Literal) and expression.is_string:
        text = expression.this
        if text.startswith("{") and text.endswith("}"):
            return ["[]" if k.strip().isdigit() else k.strip().strip('"') for k in text[1:-1].split(",") if k.strip()]
        return [text]
    return None


JSON_STEPS = (exp.JSONExtract, exp.JSONExtractScalar, exp.JSONBExtract, exp.JSONBExtractScalar)


def _validate_json_keys(ast, jsonb: JsonbSchema, physical: dict[str, TableSchema]) -> None:
    known = {(c.table, c.column): {kp.path for kp in c.key_paths} for c in jsonb.columns}
    lists: dict[str, tuple] = {}  # alias of a list element -> (table, column, path)

    def resolve(node):
        """(table key, column, path steps) of a JSON expression, or None when unknown."""
        while isinstance(node, (exp.Paren, exp.Cast)):
            node = node.this
        if isinstance(node, JSON_STEPS):
            base, keys = resolve(node.this), _keys(node.expression)
            return (base[0], base[1], base[2] + keys) if base and keys is not None else None
        if not isinstance(node, exp.Column):
            return None
        name, ref = _name(node.this), node.table.lower()
        if ref in lists:
            return lists[ref]
        if not ref and name in lists:
            return lists[name]
        candidates = [physical[ref]] if ref in physical else ([] if ref else list(physical.values()))
        matches = {t.key for t in candidates if (t.key, name) in known}
        return (matches.pop(), name, []) if len(matches) == 1 else None

    for node in ast.find_all(exp.Lateral, exp.Table):
        function = node.this
        if isinstance(function, exp.Anonymous) and str(function.name).lower() in ARRAY_FUNCTIONS and function.expressions:
            base, alias = resolve(function.expressions[0]), node.args.get("alias")
            if base and alias:
                element = (base[0], base[1], base[2] + ["[]"])
                for identifier in [alias.this, *(alias.args.get("columns") or [])]:
                    if identifier:
                        lists[identifier.name.lower()] = element

    for node in ast.find_all(*JSON_STEPS):
        target = resolve(node)
        if not target:
            continue
        table, column, steps = target
        paths = known[(table, column)]
        if not paths:
            continue
        path = ""
        for step in steps:
            path += step if step == "[]" else (f".{step}" if path else step)
        if path not in paths and not any(p.startswith((path + ".", path + "[]")) for p in paths):
            raise SchemaValidationError(f"JSON key '{path}' does not exist in {table}.{column}. "
                                        + _suggest(path, sorted(paths)))
