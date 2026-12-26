"""Prepares everything before the API starts. Safe to run at every start."""
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from api.routes_admin import create_account
from database import db, isolation
from execution import superset_admin
from execution.superset_client import admin_session
from schema.data_model import current_data_model
from services import catalog, installation, organizations, questions

log = logging.getLogger("nl2sql")


def prepare_data():
    if config.DATABASE_MODE == "external":
        installation.use_external()
    elif not db.get_setting("database"):
        if not config.SAMPLE_DATA:
            log.info("No database yet: open %s to install one", config.PUBLIC_URL)
            return
        installation.install_sample()
    schema = catalog.relational_schema()
    log.info("Exposed tables: %s", ", ".join(schema.by_key()))
    isolation.apply_isolation(schema)

    known = isolation.organization_names(current_data_model())
    prepared = {r["id"] for r in db.all_rows("SELECT id FROM organizations")}
    everyone = config.env_bool("PREPARE_ALL_ORGANIZATIONS", "false")
    for org_id in sorted(set(known) if everyone else set(known) & prepared):
        started = time.time()
        organizations.ensure_ready(org_id)
        log.info("Organization %s ready (%.1f s)", org_id, time.time() - started)
    log.info("Old answers removed: %s", questions.purge_old_answers())


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db.run((Path("database") / "app_schema.sql").read_text(encoding="utf-8"))
    superset_admin.ensure_base_roles(admin_session())
    username, password = os.getenv("ADMIN_USERNAME"), os.getenv("ADMIN_PASSWORD")
    if username and password and not db.one("SELECT 1 AS found FROM app_users WHERE username = %s", (username.lower(),)):
        create_account(username, password, None, "Administrator", "admin")
        log.info("Administrator account created: %s", username)
    prepare_data()


if __name__ == "__main__":
    main()
