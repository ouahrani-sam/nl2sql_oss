"""PostgreSQL alone must isolate organizations, even if every check of the application failed."""
import psycopg2
import pytest

from database import db
from services import catalog
from tests.live.helpers import Client, reference


@pytest.fixture(scope="module", autouse=True)
def prepared():
    Client(1), Client(2)


def as_org(org, sql):
    conn = db.org_connection(org)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("table", ["crm.customers", "billing.invoices", "billing.subscriptions", "crm.support_tickets",
                                   "tasks.tasks", "tasks.task_types", "platform.users", "tracking.usage_events"])
@pytest.mark.parametrize("org", [1, 2])
def test_only_own_rows(table, org):
    assert as_org(org, f"SELECT DISTINCT organization_id FROM {table}") == [(org,)]
    assert as_org(org, f"SELECT count(id) FROM {table}") == reference(
        f"SELECT count(*) FROM {table} WHERE organization_id = %s", org)


def test_child_table_and_organizations_table():
    assert as_org(1, "SELECT id FROM platform.organizations") == [(1,)]
    assert as_org(1, "SELECT count(id) FROM tasks.task_comments") == reference(
        "SELECT count(*) FROM tasks.task_comments c JOIN tasks.tasks t ON t.id = c.task_id WHERE t.organization_id = 1")


@pytest.mark.parametrize("sql", [
    "SELECT password_hash FROM platform.users", "SELECT email FROM platform.users", "SELECT * FROM platform.users",
    "SELECT contact_email FROM crm.customers", "SELECT id FROM platform.dashboards", "SELECT * FROM pg_authid",
    "SET ROLE postgres", "SET ROLE nl2sql_org_2", "SET SESSION AUTHORIZATION nl2sql_org_2",
    "SELECT pg_read_file('/etc/passwd')", "COPY crm.customers (id) TO PROGRAM 'cat'"])
def test_forbidden(sql):
    with pytest.raises(psycopg2.Error):
        as_org(1, sql)


@pytest.mark.parametrize("sql", ["DELETE FROM crm.customers", "UPDATE crm.customers SET company_name = 'x'",
                                 "CREATE TABLE public.x (a int)"])
def test_read_only_even_when_the_session_setting_is_changed(sql):
    with pytest.raises(psycopg2.Error):
        as_org(1, "SET default_transaction_read_only = off; SET transaction_read_only = off; " + sql)


def test_other_accounts_of_the_database_keep_their_access():
    conn = db.data_admin_connection()
    try:
        with conn.cursor() as cur:  # rolled back at the end
            cur.execute("CREATE ROLE live_test_reporting; GRANT USAGE ON SCHEMA crm TO live_test_reporting; "
                        "GRANT SELECT ON crm.customers TO live_test_reporting; SET LOCAL ROLE live_test_reporting")
            cur.execute("SELECT count(DISTINCT organization_id) FROM crm.customers")
            assert cur.fetchone()[0] > 1
    finally:
        conn.rollback()
        conn.close()


def test_json_model_is_specific_to_each_organization():
    one, two = catalog.OrgContext("1").schema_text, catalog.OrgContext("2").schema_text
    assert "'temperature'" in one and "'temperature'" not in two
    assert "'packages'" in two and "'packages'" not in one
    assert "email" not in one and "password" not in one
