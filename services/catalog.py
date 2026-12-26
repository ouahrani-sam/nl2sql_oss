"""Data model in memory: relational part shared by all, JSON structure per organization."""
import threading
import time

from database import db
from llm.prompt_builder import build_base, build_sql_prompt
from resources.business_rules.loader import load_business_rules
from schema.data_model import current_data_model
from schema.introspection import get_relational_schema
from schema.jsonb_discovery import discover_codes, discover_jsonb_schema
from schema.schema_formatter import build_schema_text
from sql_pipeline.business_rules import apply_business_rules
from sql_pipeline.cost_estimation import CostEstimationError, QueryTooExpensiveError, check_query_cost
from sql_pipeline.schema_validation import SchemaValidationError, validate_schema_references
from sql_pipeline.tenant_isolation import IsolationViolation, parse_single, secure_query, tenant_filter

TTL = 3600
_cache, _lock = {}, threading.Lock()
VALIDATION_ERRORS = (IsolationViolation, SchemaValidationError, CostEstimationError, QueryTooExpensiveError)


def _cached(key, load):
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    value = load()
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def clear():
    with _lock:
        _cache.clear()


def relational_schema():
    def load():
        conn = db.data_admin_connection()
        try:
            return get_relational_schema(conn, current_data_model())
        finally:
            conn.close()
    return _cached("relational", load)


class OrgContext:
    """Everything needed to write and check SQL for one organization."""

    def __init__(self, organization_id):
        self.organization_id = organization_id
        self.rules = load_business_rules(organization_id)
        full = relational_schema()
        self.all_tables = full.by_key()
        self.schema = apply_business_rules(full, self.rules)
        limit = lambda t, org: tenant_filter(t, org, self.all_tables)
        conn = db.org_connection(organization_id)
        try:
            self.schema = discover_codes(conn, self.schema, organization_id, limit)
            self.tables = self.schema.by_key()
            self.jsonb = discover_jsonb_schema(conn, self.schema, organization_id, limit,
                                               current_data_model()["json"])
        finally:
            conn.close()
        self.schema_text = build_schema_text(self.schema, self.jsonb)
        cents = [f"{t.key}.{c.name}" for t in self.schema.tables for c in t.columns if c.name.endswith("_cents")]
        if cents:  # said only when it applies: otherwise the model divides other amounts too
            self.rules["notes"] = [f"Only these columns are in cents: {', '.join(cents)}. Divide them by 100.0 and name the "
                                   "result without _cents. Never divide other amounts."] + (self.rules.get("notes") or [])
        self.prompt_base = build_base(self.schema_text, self.rules)
        self.max_rows = int(self.rules["max_row_limit"])

    def prompt(self, question, failures=()):
        return build_sql_prompt(self.prompt_base, question, failures)

    def check(self, raw_sql: str) -> str:
        """All the controls that precede execution. Returns the SQL limited to the organization."""
        ast = parse_single(raw_sql)
        validate_schema_references(ast, self.schema, self.jsonb)
        scoped, _ = secure_query(raw_sql, self.tables, self.organization_id, self.max_rows, self.all_tables)
        conn = db.org_connection(self.organization_id)
        try:  # EXPLAIN also makes PostgreSQL verify every name and type, without running the query
            check_query_cost(conn, scoped, float(self.rules["max_query_cost"]))
        finally:
            conn.close()
        return scoped


def org_context(organization_id) -> OrgContext:
    return _cached(("org", organization_id), lambda: OrgContext(organization_id))
