"""Superset REST sessions. Credentials stay on the server and are never returned to a browser."""
import threading
from urllib.parse import quote

import requests

import config


class SupersetError(Exception):
    pass


class SupersetExecutionError(SupersetError):
    """The database refused or failed to run a query."""


class SupersetSession:
    def __init__(self, username, password):
        self.username, self.password, self.base = username, password, config.SUPERSET_HOST
        self.login()

    def login(self):
        self.http = requests.Session()
        # Superset closes idle connections after 2 seconds: reusing one at that moment fails at random
        self.http.headers["Connection"] = "close"
        try:
            response = self.http.post(f"{self.base}/api/v1/security/login", timeout=30, json={
                "username": self.username, "password": self.password, "provider": "db", "refresh": False})
            if response.status_code != 200:
                raise SupersetError(f"Superset login failed for {self.username} ({response.status_code})")
            self.token = response.json()["access_token"]
            response = self.http.get(f"{self.base}/api/v1/security/csrf_token/", timeout=30,
                                     headers={"Authorization": f"Bearer {self.token}"})
            response.raise_for_status()
            self.csrf = response.json()["result"]
        except requests.RequestException as error:
            raise SupersetError(f"Cannot reach Superset: {error}") from None

    def request(self, method, path, body=None, timeout=90):
        for attempt in (1, 2):
            try:
                response = self.http.request(method, self.base + path, json=body, timeout=timeout, headers={
                    "Authorization": f"Bearer {self.token}", "X-CSRFToken": self.csrf, "Referer": self.base})
            except requests.RequestException as error:
                raise SupersetError(f"Superset request failed: {error}") from None
            if response.status_code == 401 and attempt == 1:
                self.login()  # expired token
                continue
            return response

    def call(self, method, path, body=None):
        response = self.request(method, path, body)
        if not response.ok:
            raise SupersetError(f"{method} {path} -> {response.status_code}: {response.text[:400]}")
        return response.json() if response.content else {}

    def find(self, path, column, value):
        """First object whose `column` equals `value`."""
        value = str(value).replace("!", "!!").replace("'", "!'")
        rison = f"(filters:!((col:{column},opr:eq,value:'{value}')),page_size:100)"
        result = self.call("GET", f"{path}?q={quote(rison, safe='')}").get("result", [])
        return result[0] if result else None


_sessions, _lock = {}, threading.Lock()


def _session(username, password) -> SupersetSession:
    with _lock:
        if username not in _sessions:
            _sessions[username] = SupersetSession(username, password)
        return _sessions[username]


def admin_session() -> SupersetSession:
    return _session(config.SUPERSET_ADMIN_USER, config.SUPERSET_ADMIN_PASSWORD)


def org_session(organization_id) -> SupersetSession:
    """Session of the organization's own Superset user, limited by its Superset role."""
    return _session(config.org_role(organization_id), config.org_secret(organization_id, "superset"))


def forget_org_session(organization_id):
    with _lock:
        _sessions.pop(config.org_role(organization_id), None)


def execute_query(organization_id, database_id: int, sql: str, max_rows: int) -> dict:
    """Runs validated SQL in Superset SQL Lab, as the organization's own user."""
    response = org_session(organization_id).request("POST", "/api/v1/sqllab/execute/", {
        "database_id": database_id, "sql": sql, "runAsync": False, "select_as_cta": False,
        "queryLimit": max_rows, "expand_data": False})
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not response.ok or data.get("status") == "failed" or data.get("error"):
        errors = data.get("errors") or []
        message = data.get("error") or data.get("message") or (errors[0].get("message") if errors else None)
        raise SupersetExecutionError(str(message or f"Superset returned {response.status_code}")[:500])
    columns = [{"name": c.get("column_name") or c.get("name"), "type": str(c.get("type") or "STRING").upper(),
                "is_date": bool(c.get("is_dttm"))} for c in data.get("columns", [])]
    return {"columns": columns, "rows": data.get("data", [])}
