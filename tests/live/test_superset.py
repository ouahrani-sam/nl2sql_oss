"""Superset RBAC and embedding."""
import json

import pytest
import requests

import config
from database import db
from execution import superset_content
from execution.superset_client import SupersetError, admin_session, execute_query, org_session
from services import catalog
from tests.live.helpers import API, Client, platform_token


@pytest.fixture(scope="module")
def orgs():
    Client(1), Client(2)
    return {r["id"]: r for r in db.all_rows("SELECT * FROM organizations WHERE id IN ('1', '2')")}


def test_query_runs_in_superset_as_the_organization(orgs):
    for org in ("1", "2"):
        result = execute_query(org, orgs[org]["superset_database_id"],
                               "SELECT DISTINCT organization_id FROM billing.invoices", 100)
        assert result["rows"] == [{"organization_id": int(org)}]


def test_role_cannot_use_the_connection_of_another_organization(orgs):
    with pytest.raises(SupersetError):
        execute_query("1", orgs["2"]["superset_database_id"], "SELECT 1 AS a", 10)


def test_superset_refuses_writes(orgs):
    with pytest.raises(SupersetError):
        execute_query("1", orgs["1"]["superset_database_id"], "DELETE FROM crm.customers", 10)


def test_organization_user_cannot_administer_superset():
    session = org_session("1")
    for method, path, body in [("GET", "/api/v1/security/users/", None), ("GET", "/api/v1/security/roles/", None),
                               ("POST", "/api/v1/database/", {"database_name": "x", "sqlalchemy_uri": "sqlite://"}),
                               ("POST", "/api/v1/security/guest_token/", {"user": {}, "resources": [], "rls": []})]:
        assert session.request(method, path, body).status_code in (401, 403, 404), path


def test_row_level_security_rules_exist(orgs):
    for org in ("1", "2"):
        rule = admin_session().find("/api/v1/rowlevelsecurity/", "name", config.org_role(org))
        full = admin_session().call("GET", f"/api/v1/rowlevelsecurity/{rule['id']}")["result"]
        assert full["clause"] == f"tenant_org_id = '{org}'" and full["tables"]
        assert [r["id"] for r in full["roles"]] == [orgs[org]["superset_role_id"]]


def guest_get(token, path):
    return requests.get(config.SUPERSET_HOST + path, headers={"X-GuestToken": token}, timeout=60)


def chart_payload(chart_id, dashboard_id):
    params = json.loads(admin_session().call("GET", f"/api/v1/chart/{chart_id}")["result"]["params"])
    dataset = int(params["datasource"].split("__")[0])
    metrics = params.get("metrics") or ([params["metric"]] if params.get("metric") else [])
    query = {"columns": params.get("groupby") or [], "metrics": metrics, "row_limit": 1000, "filters": []}
    if params.get("query_mode") == "raw":
        query = {"columns": params["all_columns"], "metrics": [], "row_limit": 1000, "filters": []}
    return {"datasource": {"id": dataset, "type": "table"}, "queries": [query], "result_format": "json", "result_type": "full",
            "form_data": {**params, "slice_id": chart_id, "dashboardId": dashboard_id}}


def test_guest_sees_its_dashboard_and_no_other(orgs):
    first, second = Client(1), Client(2)
    mine, other = first.call("GET", "/dashboards").json()[0], second.call("GET", "/dashboards").json()[0]
    assert first.call("POST", f"/dashboards/{other['id']}/access").status_code == 404
    token = first.call("POST", f"/dashboards/{mine['id']}/access").json()["token"]
    rows = {d["id"]: d for d in db.all_rows("SELECT id, superset_id FROM dashboards")}
    for dashboard, expected in ((mine, 200), (other, 403)):
        superset_id = rows[dashboard["id"]]["superset_id"]
        charts = admin_session().call("GET", f"/api/v1/dashboard/{superset_id}/charts")["result"]
        assert charts
        for chart in charts:
            if chart["form_data"]["viz_type"] != "big_number_total":
                continue
            response = requests.post(f"{config.SUPERSET_HOST}/api/v1/chart/data", headers={"X-GuestToken": token},
                                     json=chart_payload(chart["id"], superset_id), timeout=60)
            assert response.status_code == expected, response.text[:300]
            if expected == 200:
                assert "query" not in response.json()["result"][0]  # guests never see the SQL
    assert guest_get(token, "/api/v1/database/").status_code in (401, 403) or not guest_get(token, "/api/v1/database/").json()["result"]


def test_guest_token_of_another_organization_shows_nothing(orgs):
    """Row-level security of the guest token, tested on its own by bypassing the application."""
    row = db.one("SELECT * FROM dashboards WHERE organization_id = '1' AND template_key = 'overview'")
    charts = admin_session().call("GET", f"/api/v1/dashboard/{row['superset_id']}/charts")["result"]
    chart = next(c for c in charts if c["slice_name"] == "Customers")
    seen = {}
    for org in ("1", "2"):
        token = superset_content.guest_token(admin_session(), row["embedded_uuid"], org, "live-test")
        response = requests.post(f"{config.SUPERSET_HOST}/api/v1/chart/data", headers={"X-GuestToken": token},
                                 json=chart_payload(chart["id"], row["superset_id"]), timeout=60)
        assert response.status_code == 200, response.text[:300]
        seen[org] = [v for r in response.json()["result"][0]["data"] for v in r.values() if v]
    assert seen["1"] and not seen["2"]


def test_ready_dashboards_are_complete(orgs):
    for org in ("1", "2"):
        dashboards = db.all_rows("SELECT * FROM dashboards WHERE organization_id = %s AND kind = 'ready'", (org,))
        assert {d["template_key"] for d in dashboards} == {"overview", "tasks"}
        counts = {d["template_key"]: len(admin_session().call("GET", f"/api/v1/dashboard/{d['superset_id']}/charts")["result"])
                  for d in dashboards}
        assert counts == {"overview": 8, "tasks": 6}


def test_platform_access():
    token = platform_token(1, can_ask=False)
    post = lambda t: requests.post(f"{API}/session", json={"platform_token": t}, timeout=60)
    response = post(token)
    me = requests.get(f"{API}/me", headers={"Authorization": f"Bearer {response.json()['session_token']}"}, timeout=30).json()
    assert me["organization_id"] == "1" and me["can_ask"] is False and me["admin"] is False
    assert post(token).status_code == 401  # second use
    assert post(platform_token(999)).status_code == 403  # not an organization of the platform
    assert post(token[:-3] + "abc").status_code == 401
    assert Client(1, can_ask=False).call("POST", "/questions", {"question": "How many customers?"}).status_code == 403


def test_checked_sql_matches_the_catalog():
    context = catalog.org_context("1")
    with pytest.raises(catalog.VALIDATION_ERRORS):
        context.check("SELECT sum(company_name) FROM crm.customers")  # valid names, impossible type
