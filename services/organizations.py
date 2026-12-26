"""Prepares an organization: PostgreSQL role, Superset connection/role/user/RLS and ready-made dashboards."""
import hashlib
import json
import logging
import threading
from collections import defaultdict
from pathlib import Path

import yaml

import config
from database import db, isolation
from execution import superset_admin, superset_content
from execution.superset_client import SupersetError, admin_session, execute_query
from llm.chart_suggester import describe_columns, fit_chart
from resources.business_rules.loader import load_business_rules
from schema.data_model import current_data_model
from services import catalog

log = logging.getLogger("nl2sql")
TEMPLATES = Path("resources/dashboards")
CONTENT_FORMAT = 5  # increase when the code builds roles, datasets or charts differently
_locks = defaultdict(threading.Lock)


class UnknownOrganization(Exception):
    pass


def load_templates() -> list[dict]:
    """Files written by hand when there are some, otherwise the dashboards created for the database."""
    return load_template_files() or db.active_database().get("dashboards") or []


def load_template_files() -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(TEMPLATES.glob("*.yaml"))]


def _version(organization_id) -> str:
    """Changes whenever something that affects an organization's setup changes."""
    parts = [CONTENT_FORMAT, load_templates(), current_data_model(), load_business_rules(organization_id), config.PUBLIC_URL,
             config.DB_HOST_FROM_SUPERSET, config.DB_PORT_FROM_SUPERSET, db.active_database()["name"],
             config.org_secret(organization_id, "version")]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def lock(organization_id):
    return _locks[str(organization_id)]


def ensure_ready(organization_id, force=False) -> dict:
    """Returns the organization's row, after preparing it if it is new or out of date."""
    org_id = config.check_org_id(organization_id)
    with lock(org_id):
        row = db.one("SELECT * FROM organizations WHERE id = %s", (org_id,))
        version = _version(org_id)
        if row and row["content_version"] == version and not force:
            return row
        model = current_data_model()
        names = isolation.organization_names(model)
        if org_id not in names:
            raise UnknownOrganization("Unknown organization")
        name = names[org_id]
        log.info("Preparing organization %s", org_id)
        rules = load_business_rules(org_id)
        isolation.ensure_org_role(org_id, int(rules["statement_timeout_ms"]))
        session = admin_session()
        database_id, role_id = superset_admin.ensure_org_access(session, org_id, name)
        db.run("""INSERT INTO organizations(id, name, superset_database_id, superset_role_id) VALUES (%s, %s, %s, %s)
                  ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, superset_role_id = EXCLUDED.superset_role_id,
                    superset_database_id = EXCLUDED.superset_database_id""", (org_id, name, database_id, role_id))
        _install_dashboards(session, org_id, database_id, role_id)
        db.run("UPDATE organizations SET content_version = %s, provisioned_at = now() WHERE id = %s", (version, org_id))
        db.audit("organization_prepared", org_id)
        return db.one("SELECT * FROM organizations WHERE id = %s", (org_id,))


def _install_dashboards(session, org_id, database_id, role_id):
    context, templates = catalog.org_context(org_id), load_templates()
    old = {r["template_key"]: r for r in db.all_rows(
        "SELECT * FROM dashboards WHERE organization_id = %s AND kind = 'ready'", (org_id,))}
    for template in templates:
        charts, datasets = [], []
        for spec in template["charts"]:
            try:
                scoped = context.check(spec["sql"])
                result = execute_query(org_id, database_id, scoped, context.max_rows)
            except (*catalog.VALIDATION_ERRORS, SupersetError) as error:
                # e.g. a JSON item that this organization does not use
                log.warning("Organization %s: chart '%s' left out: %s", org_id, spec["title"], error)
                continue
            columns = describe_columns(result["columns"], result["rows"])
            chart = {"chart_type": spec["type"], "chart_name": spec["title"], "x_axis": spec.get("x"),
                     "y_axis": spec.get("y"), "series": spec.get("series")}
            if spec["type"] not in ("table", "big_number") and result["rows"]:
                chart = fit_chart(chart, columns, result["rows"], spec["title"])
            dataset = superset_content.create_dataset(
                session, database_id, superset_content.scoped_dataset_sql(scoped, org_id),
                f"{template['key']} - {spec['title']} ({_short_id()})", columns)
            datasets.append(dataset)
            charts.append({"id": superset_content.create_chart(session, dataset, chart, columns),
                           "name": spec["title"], "width": spec.get("width", 6), "height": spec.get("height", 50)})
        if template["key"] in old:
            remove_dashboard(session, old.pop(template["key"]))
        if not charts:
            continue
        superset_admin.protect_dataset(session, org_id, role_id, datasets)
        superset_id, embedded = superset_content.create_dashboard(session, template["title"], role_id)
        superset_content.set_layout(session, superset_id, template["title"], charts)
        db.run("""INSERT INTO dashboards(organization_id, kind, template_key, title, description, superset_id, embedded_uuid)
                  VALUES (%s, 'ready', %s, %s, %s, %s, %s)""",
               (org_id, template["key"], template["title"], template.get("description", ""), superset_id, embedded))
    for row in old.values():  # templates that no longer exist
        remove_dashboard(session, row)


def _short_id():
    import secrets
    return secrets.token_hex(4)


def remove_dashboard(session, row):
    """Deletes a dashboard with its charts and datasets, in Superset and here."""
    try:
        charts = superset_content.dashboard_charts(session, row["superset_id"])
    except SupersetError:
        charts = []
    datasets = set()
    for chart in charts:
        try:
            params = session.call("GET", f"/api/v1/chart/{chart['id']}")["result"].get("params")
            source = json.loads(params or "{}").get("datasource", "")
            datasets.add(source.split("__")[0] if source else None)
        except (SupersetError, ValueError):
            pass
    superset_content.delete_quietly(session, "dashboard", row["superset_id"])
    for chart in charts:
        superset_content.delete_quietly(session, "chart", chart["id"])
    for dataset in filter(None, datasets):
        superset_content.delete_quietly(session, "dataset", dataset)
    db.run("DELETE FROM dashboards WHERE id = %s", (row["id"],))
