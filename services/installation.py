"""Installs the database given by the administrator.

file -> new PostgreSQL database -> detection -> check by the administrator -> activation.
The database in use is not touched until the new one is confirmed.
"""
import logging
import os
import secrets
import threading
import time
from pathlib import Path

import psycopg2
import yaml
from psycopg2 import sql

import config
from database import db, isolation
from importer import auto_dashboards, detect
from importer.postgres_file import file_format, import_dump, import_sql
from importer.sqlite_file import ImportFailed, import_sqlite
from schema.data_model import complete_data_model, is_excluded
from schema.introspection import get_relational_schema
from services import catalog, organizations
from services import questions as questions_service

log = logging.getLogger("nl2sql")
IMPORTERS = {"sqlite": import_sqlite, "dump": import_dump, "sql": import_sql}
DEMO = Path("demo")
_busy = threading.Lock()


class InstallationError(ValueError):
    """Shown to the administrator."""


def require_hosted():
    if config.DATABASE_MODE != "hosted":
        raise InstallationError("This installation uses an external database, set in .env")


def _state(**values):
    db.set_setting("import", {**(db.get_setting("import") or {}), **values})


def status() -> dict:
    active, pending = db.get_setting("database"), db.get_setting("import")
    if pending:
        pending = {k: pending.get(k) for k in ("state", "step", "percent", "label", "error", "notes", "proposal", "vocabulary")}
    return {"mode": config.DATABASE_MODE, "max_mb": config.MAX_UPLOAD_MB, "import": pending,
            "active": active and {k: active.get(k) for k in ("label", "installed_at")}}


# ---------------------------------------------------------------- databases
def _run_on_server(*statements):
    conn = db.server_connection()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for statement in statements:
                cur.execute(statement)
    finally:
        conn.close()


def _drop(name):
    if name and name.startswith("data_"):
        _run_on_server(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _create_database() -> str:
    """Empty database owned by an account without any privilege on the server."""
    name = f"data_{int(time.time())}_{secrets.token_hex(3)}"
    role, password = sql.Identifier(config.IMPORT_ROLE), sql.Literal(config.import_secret())
    conn = db.server_connection()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (config.IMPORT_ROLE,))
            if cur.fetchone():
                cur.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(role, password))
            else:
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}")
                            .format(role, password))
            cur.execute(sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' TEMPLATE template0").format(
                sql.Identifier(name), role))
            cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
    finally:
        conn.close()
    return name


def recover():
    """At start: an import interrupted by a restart is cancelled and leftovers are removed."""
    if config.DATABASE_MODE != "hosted":
        return
    pending = db.get_setting("import") or {}
    if pending.get("state") in ("loading", "activating"):
        _state(state="failed", error="The server restarted during the installation. Please try again.", name=None)
        pending = {}
    keep = {(db.get_setting("database") or {}).get("name"), pending.get("name")}
    conn = db.server_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT datname FROM pg_database WHERE datname LIKE 'data\\_%'")
            names = [r[0] for r in cur.fetchall()]
    finally:
        conn.close()
    for name in names:
        if name not in keep:
            _drop(name)


# ---------------------------------------------------------------- import
def _background(work):
    if not _busy.acquire(blocking=False):
        raise InstallationError("An installation is already running")

    def run():
        try:
            work()
        except ImportFailed as error:
            _state(state="failed", error=str(error))
        except Exception:
            log.exception("installation failed")
            _state(state="failed", error="An unexpected error occurred. The details are in the application log.")
        finally:
            _busy.release()
    try:
        threading.Thread(target=run, daemon=True, name="installation").start()
    except Exception:
        _busy.release()
        raise


def start_import(path: str, label: str, user_key: str):
    """Loads the uploaded file. The temporary file is always removed."""
    require_hosted()

    def work():
        previous = (db.get_setting("import") or {}).get("name")
        db.set_setting("import", {"state": "loading", "step": "", "percent": 0, "label": label})
        _drop(previous)
        name = _create_database()
        _state(name=name)
        try:
            last = [0.0]

            def progress(share, text):
                if time.time() - last[0] > 1:
                    last[0] = time.time()
                    _state(percent=int(share * 100), step=text)
            kind = file_format(path)
            conn = db.server_connection(name, config.IMPORT_ROLE, config.import_secret())
            try:
                notes = IMPORTERS[kind](path, conn, progress)
            finally:
                conn.close()
            conn = db.server_connection(name)
            try:
                conn.autocommit = True
                with conn.cursor() as cur:
                    cur.execute("ANALYZE")
                choices = _previous_choices(conn)
                proposal = propose(conn, choices)
            finally:
                conn.close()
            _state(state="review", percent=100, step="", notes=notes[:50], proposal=proposal,
                   vocabulary=(db.get_setting("database") or {}).get("notes") if choices else [])
            db.audit("database_loaded", None, user_key, file=label, format=kind, tables=len(proposal["tables"]))
        except BaseException:
            _state(name=None)
            _drop(name)
            raise

    def guarded():
        try:
            work()
        finally:
            if os.path.exists(path):
                os.unlink(path)
    _background(guarded)


# ---------------------------------------------------------------- detection and check
def propose(conn, choices: dict | None = None) -> dict:
    """What was understood of the database, given the administrator's choices if any."""
    choices = choices or {}
    schemas = detect.user_schemas(conn)
    if not schemas:
        raise ImportFailed("This file contains no table")
    raw = _everything(conn)
    counts = detect.row_counts(conn, raw)
    relations = detect.infer_relations(conn, raw)
    columns = detect.organization_columns(raw)
    column = choices.get("organization_column") if choices.get("organization_column") in columns else (columns or [None])[0]
    single = choices["single"] if choices.get("single") is not None else column is None
    if not single and not column:
        raise InstallationError("No column identifies an organization in this database")
    model = {"schemas": schemas, "relations": relations, "auto_parents": True,
             "excluded_columns": detect.SECRET_COLUMNS + [c for c in choices.get("hidden_columns") or [] if c],
             "excluded_tables": [t for t in choices.get("hidden_tables") or [] if t in counts]}
    if single:
        name = (choices.get("organization_name") or "").strip()[:120] or "My organization"
        model["single_organization"] = {"id": "1", "name": name}
    else:
        model["organization_column"] = column
        model["organizations"] = detect.organizations_table(raw, column)
        model["tables"] = {t: {"shared": True} for t in choices.get("shared_tables") or [] if t in counts}
    exposed = get_relational_schema(conn, complete_data_model({**model, "excluded_tables": []})).by_key()
    tables = []
    for t in raw.tables:
        rule = exposed[t.key].tenant if t.key in exposed else None
        tables.append({"key": t.key, "rows": counts[t.key], "columns": len(t.columns),
                       "link": "single" if single else rule.kind if rule else "none",
                       "through": rule.parent if rule and rule.kind == "parent" else None,
                       "hidden": t.key in model["excluded_tables"],
                       "hidden_columns": [c.name for c in t.columns
                                          if is_excluded(f"{t.key}.{c.name}", model["excluded_columns"])]})
    if single:
        found = {"1": model["single_organization"]["name"]}
    else:
        with conn.cursor() as cur:
            found = isolation.read_organizations(cur, complete_data_model(model))
    return {"single": single, "organization_column": None if single else column, "organization_columns": columns,
            "organizations": [{"id": k, "name": v} for k, v in list(found.items())[:200]],
            "organization_count": len(found), "tables": tables, "relations": len(relations), "model": model}


def _pending() -> dict:
    pending = db.get_setting("import") or {}
    if pending.get("state") != "review":
        raise InstallationError("There is no database to check")
    return pending


def preview(choices: dict) -> dict:
    conn = db.server_connection(_pending()["name"])
    try:
        proposal = propose(conn, choices)
    finally:
        conn.close()
    _state(proposal=proposal)
    return status()


def confirm(notes: list[str], user_key: str):
    """Puts the checked database in service."""
    require_hosted()
    pending = _pending()
    proposal = pending["proposal"]
    if not proposal["organizations"]:
        raise InstallationError("No organization was found in this database")
    if all(t["hidden"] or t["link"] == "none" for t in proposal["tables"]):
        raise InstallationError("Every table is hidden: there would be nothing to analyse")

    def work():
        _state(state="activating", step="", percent=0)
        activate(pending["name"], pending["label"], proposal["model"], notes)
        db.set_setting("import", None)
        db.audit("database_installed", None, user_key, file=pending["label"])
    _background(work)


def activate(name, label, model, notes=(), dashboards=None, questions=None):
    previous = db.get_setting("database")
    record = {"name": name, "label": label, "model": model, "notes": [n for n in notes if n.strip()][:100],
              "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if dashboards is None:
        dashboards, questions = generate_content(name, model)
    record.update(dashboards=dashboards, questions=questions, tables=_tables(name))
    different = bool(previous) and not set(previous.get("tables") or []) <= set(record["tables"])
    accounts = _detach_accounts() if different else []
    db.set_setting("database", record)
    db.run("UPDATE organizations SET content_version = NULL, provisioned_at = NULL")
    catalog.clear()
    try:
        isolation.apply_isolation(catalog.relational_schema())
        first = next(iter(isolation.organization_names(complete_data_model(model))), None)
        if first:  # proves that everything works before the previous database is dropped
            organizations.ensure_ready(first)
    except Exception:
        db.set_setting("database", previous)
        db.run("UPDATE organizations SET content_version = NULL")  # their connection may already point to the new one
        for account in accounts:
            db.run("UPDATE app_users SET organization_id = %s, role = %s WHERE id = %s",
                   (account["organization_id"], account["role"], account["id"]))
        catalog.clear()
        raise
    if different:
        questions_service.forget_everything()
    if previous and previous["name"] != name:
        _drop(previous["name"])


def _tables(name) -> list[str]:
    """Every table of the database, exposed or not."""
    conn = db.server_connection(name)
    try:
        return sorted(_everything(conn).by_key())
    finally:
        conn.close()


def _everything(conn):
    return get_relational_schema(conn, complete_data_model({
        "schemas": detect.user_schemas(conn), "single_organization": {"id": "1", "name": "-"}}))


def _previous_choices(conn) -> dict | None:
    """When the file is an update of the database in use, the administrator does not have to choose again."""
    active = db.get_setting("database")
    if not active or not set(active.get("tables") or [None]) <= set(_everything(conn).by_key()):
        return None
    model = active["model"]
    single = model.get("single_organization")
    return {"single": bool(single), "organization_name": single and single["name"],
            "organization_column": model.get("organization_column"),
            "shared_tables": [k for k, v in (model.get("tables") or {}).items() if v.get("shared")],
            "hidden_tables": model.get("excluded_tables") or [],
            "hidden_columns": [c for c in model.get("excluded_columns") or [] if c not in detect.SECRET_COLUMNS]}


def _detach_accounts() -> list[dict]:
    """Another database: organization 2 is not the same organization any more, so nobody may keep access to it.

    The role becomes "user", because an administrator without organization manages the whole portal.
    """
    accounts = db.all_rows("SELECT id, organization_id, role FROM app_users WHERE organization_id IS NOT NULL")
    db.run("UPDATE app_users SET organization_id = NULL, role = 'user' WHERE organization_id IS NOT NULL")
    return accounts


def generate_content(name, model):
    conn = db.server_connection(name)
    try:
        full = complete_data_model(model)
        schema = get_relational_schema(conn, full)
        if not schema.tables:
            raise InstallationError("No table can be exposed: none is linked to an organization")
        return auto_dashboards.build(conn, schema, detect.row_counts(conn, schema), (full["organizations"] or {}).get("table"))
    finally:
        conn.close()


def cancel():
    if _busy.locked():
        raise InstallationError("An installation is already running")
    _drop((db.get_setting("import") or {}).get("name"))
    db.set_setting("import", None)


# ---------------------------------------------------------------- sample and external database
def install_sample():
    """Fictional data to try the product without a database."""
    require_hosted()
    name = _create_database()
    try:
        conn = db.server_connection(name, config.IMPORT_ROLE, config.import_secret())
        try:
            for path in sorted(DEMO.glob("*.sql")):
                import_sql(str(path), conn)
        finally:
            conn.close()
        templates = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((DEMO / "dashboards").glob("*.yaml"))]
        extra = yaml.safe_load((DEMO / "assistant.yaml").read_text(encoding="utf-8"))
        model = yaml.safe_load((DEMO / "data_model.yaml").read_text(encoding="utf-8"))
        activate(name, "Sample data", model, extra["notes"], templates, extra["questions"])
    except BaseException:
        _drop(name)
        raise


def start_sample(user_key):
    require_hosted()

    def work():
        db.set_setting("import", {"state": "loading", "step": "", "percent": 0, "label": "Sample data"})
        install_sample()
        db.set_setting("import", None)
        db.audit("database_installed", None, user_key, file="Sample data")
    _background(work)


def use_external():
    """External mode: the model comes from the file, dashboards are generated unless files exist."""
    from schema.data_model import load_data_model
    model = load_data_model()
    previous = db.get_setting("database") or {}
    dashboards, questions = generate_content(config.DB_NAME, model)
    db.set_setting("database", {"name": config.DB_NAME, "label": config.DB_NAME, "model": model, "notes": [],
                                "dashboards": dashboards, "questions": questions,
                                "installed_at": previous.get("installed_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
