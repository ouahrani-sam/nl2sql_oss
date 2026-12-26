"""Superset RBAC: one database connection, one role and one user per organization, plus RLS rules.

nl2sql_org_<id> (role)  may only use the connection of its organization
nl2sql_org_<id> (user)  runs the organization's queries; has that role and nl2sql_query
nl2sql_guest    (role)  what an embedded visitor may do; the guest token limits it to one dashboard
"""
from urllib.parse import quote, quote_plus

import config
from database.db import active_database
from execution.superset_client import SupersetError, SupersetSession, forget_org_session

QUERY_ROLE, GUEST_ROLE = "nl2sql_query", "nl2sql_guest"
QUERY_PERMISSIONS = {("can_execute_sql_query", "SQLLab"), ("can_get_results", "SQLLab"),
                     ("can_read", "SecurityRestApi")}
GUEST_PERMISSIONS = {
    ("can_read", "Dashboard"), ("can_read", "Chart"), ("can_read", "Dataset"), ("can_read", "EmbeddedDashboard"),
    ("can_read", "CurrentUserRestApi"), ("can_get_embedded", "Dashboard"), ("can_dashboard", "Superset"),
    ("can_dashboard_permalink", "Superset"), ("can_explore_json", "Superset"), ("can_time_range", "Api"),
    ("can_query_form_data", "Api"), ("can_query", "Api"), ("can_read", "DashboardFilterStateRestApi"),
    ("can_write", "DashboardFilterStateRestApi"), ("can_read", "Theme"),
}


def _permission_ids(s: SupersetSession, wanted: set) -> dict:
    """{(permission, view): id}. The newest permissions are listed first."""
    found, page = {}, 0
    while len(found) < len(wanted):
        rison = f"(order_column:id,order_direction:desc,page:{page},page_size:100)"
        items = s.call("GET", f"/api/v1/security/permissions-resources/?q={quote(rison, safe='')}").get("result", [])
        for item in items:
            key = (item["permission"]["name"], item["view_menu"]["name"])
            if key in wanted:
                found[key] = item["id"]
        if len(items) < 100:
            break
        page += 1
    return found


def ensure_role(s: SupersetSession, name: str, permissions: set) -> int:
    role = s.find("/api/v1/security/roles/", "name", name)
    role_id = role["id"] if role else s.call("POST", "/api/v1/security/roles/", {"name": name})["id"]
    ids = _permission_ids(s, permissions)
    s.call("POST", f"/api/v1/security/roles/{role_id}/permissions", {"permission_view_menu_ids": sorted(ids.values())})
    return role_id


def ensure_base_roles(s: SupersetSession) -> None:
    ensure_role(s, QUERY_ROLE, QUERY_PERMISSIONS)
    ensure_role(s, GUEST_ROLE, GUEST_PERMISSIONS)


def ensure_org_access(s: SupersetSession, organization_id, name: str) -> tuple[int, int]:
    """Creates or updates the connection, role and user of an organization. Returns (database id, role id)."""
    login = config.org_role(organization_id)
    uri = (f"postgresql+psycopg2://{quote_plus(login)}:{config.org_secret(organization_id, 'postgres')}"
           f"@{config.DB_HOST_FROM_SUPERSET}:{config.DB_PORT_FROM_SUPERSET}/{quote_plus(active_database()['name'])}")
    body = {"database_name": login, "sqlalchemy_uri": uri, "expose_in_sqllab": True, "allow_dml": False,
            "allow_file_upload": False, "allow_ctas": False, "allow_cvas": False, "allow_run_async": False}
    database = s.find("/api/v1/database/", "database_name", login)
    if database:
        database_id = database["id"]
        s.call("PUT", f"/api/v1/database/{database_id}", body)
    else:
        database_id = s.call("POST", "/api/v1/database/", body)["id"]

    access = ("database_access", f"[{login}].(id:{database_id})")
    if access not in _permission_ids(s, {access}):
        raise SupersetError(f"Superset did not create the permission {access[1]}")
    role_id = ensure_role(s, login, {access})
    query_role = s.find("/api/v1/security/roles/", "name", QUERY_ROLE)
    if not query_role:
        raise SupersetError(f"Superset role {QUERY_ROLE} is missing; run the setup again")
    profile = {"first_name": name[:60], "last_name": "NL2SQL", "email": f"{login}@nl2sql.invalid", "active": True,
               "roles": [query_role["id"], role_id], "password": config.org_secret(organization_id, "superset")}
    user = s.find("/api/v1/security/users/", "username", login)
    if user:
        s.call("PUT", f"/api/v1/security/users/{user['id']}", profile)
    else:
        s.call("POST", "/api/v1/security/users/", {**profile, "username": login})
    forget_org_session(organization_id)
    return database_id, role_id


def rls_clause(organization_id) -> str:
    return f"tenant_org_id = '{config.check_org_id(organization_id)}'"


def protect_dataset(s: SupersetSession, organization_id, role_id: int, dataset_ids: list[int]) -> None:
    """Adds datasets to the row-level security rule attached to the organization's role."""
    name = config.org_role(organization_id)
    rule = s.find("/api/v1/rowlevelsecurity/", "name", name)
    body = {"name": name, "filter_type": "Regular", "clause": rls_clause(organization_id), "roles": [role_id],
            "group_key": "", "description": "Managed by NL2SQL"}
    if not rule:
        s.call("POST", "/api/v1/rowlevelsecurity/", {**body, "tables": sorted(set(dataset_ids))})
        return
    current = s.call("GET", f"/api/v1/rowlevelsecurity/{rule['id']}")["result"].get("tables", [])
    s.call("PUT", f"/api/v1/rowlevelsecurity/{rule['id']}",
           {**body, "tables": sorted({t["id"] for t in current} | set(dataset_ids))})
