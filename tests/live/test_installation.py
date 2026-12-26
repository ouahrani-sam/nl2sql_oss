"""First start, as the client does it. Needs a NEW installation without administrator, and installs the sample at the end."""
import json
import random
import sqlite3
import subprocess
import time

import psycopg2
import pytest
import requests

import config
from database import db
from tests.live.helpers import API

PASSWORD = "live-test-pass"
state = {}


def call(method, path, body=None, token=None, data=None):
    return requests.request(method, API + path, json=body, data=data, timeout=300,
                            headers={"Authorization": f"Bearer {token or state.get('admin', '')}"})


def wait(*wanted):
    for _ in range(300):
        status = call("GET", "/admin/database").json()
        current = (status["import"] or {}).get("state", "none")
        if current in wanted:
            return status
        assert current != "failed" or "failed" in wanted, status["import"]["error"]
        time.sleep(1)
    raise TimeoutError(status)


def upload(path, name=None):
    with open(path, "rb") as f:
        response = call("PUT", f"/admin/database/file?filename={name or path.name}", data=f)
    assert response.status_code == 202, response.text


def view(org):
    response = call("POST", "/view", {"organization_id": org})
    assert response.status_code == 200, response.text
    return response.json()["session_token"]


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    """Several organizations, no declared link, mixed names: a typical .db file."""
    path, rnd = tmp_path_factory.mktemp("files") / "shop.db", random.Random(1)
    c = sqlite3.connect(path)
    c.executescript("""CREATE TABLE Companies (Id INTEGER PRIMARY KEY, Name TEXT);
        CREATE TABLE Customers (Id INTEGER PRIMARY KEY, CompanyId INTEGER, FullName TEXT, IsActive BOOLEAN, Extra TEXT);
        CREATE TABLE Orders (Id INTEGER PRIMARY KEY, CompanyId INTEGER, CustomerId INTEGER, OrderDate TEXT, TotalAmount DECIMAL(10,2), Status TEXT);
        CREATE TABLE OrderLines (Id INTEGER PRIMARY KEY, OrderId INTEGER, Product TEXT, Quantity INTEGER);
        CREATE TABLE Users (Id INTEGER PRIMARY KEY, CompanyId INTEGER, Login TEXT, PasswordHash TEXT);
        CREATE TABLE Countries (Code TEXT PRIMARY KEY, Label TEXT);""")
    c.executemany("INSERT INTO Companies VALUES (?, ?)", [(1, "Alpha"), (2, "Beta \"quoted\", SARL"), (3, "Gamma")])
    c.executemany("INSERT INTO Customers VALUES (?, ?, ?, ?, ?)", [
        (i, 1 + i % 3, f"Client {i}, l'été\nligne 2", i % 2, json.dumps({"tier": "gold" if i % 4 else "silver"})) for i in range(1, 91)])
    c.executemany("INSERT INTO Orders VALUES (?, ?, ?, ?, ?, ?)", [
        (i, 1 + (k := rnd.randint(1, 90)) % 3, k, f"2026-{1 + i % 9:02}-{1 + i % 28:02}", round(rnd.random() * 500, 2),
         rnd.choice(["new", "paid", "cancelled"])) for i in range(1, 1201)])
    c.executemany("INSERT INTO OrderLines VALUES (?, ?, ?, ?)", [(i, 1 + i % 1200, f"P{i % 9}", 1 + i % 5) for i in range(1, 3001)])
    c.executemany("INSERT INTO Users VALUES (?, ?, ?, ?)", [(i, 1 + i % 3, f"u{i}", "hash") for i in range(1, 10)])
    c.executemany("INSERT INTO Countries VALUES (?, ?)", [("DZ", "Algeria"), ("FR", "France")])
    c.commit()
    c.close()
    return path


def test_01_first_administrator():
    assert requests.get(f"{API}/settings").json()["needs_admin"] is True
    body = {"username": "owner", "password": PASSWORD, "full_name": "Owner"}
    assert requests.post(f"{API}/setup/admin", json={**body, "code": "WRONG-CODE-0000"}).status_code == 401
    response = requests.post(f"{API}/setup/admin", json={**body, "code": config.SETUP_CODE.lower().replace("-", " ")})
    assert response.status_code == 200, response.text
    state["admin"] = response.json()["session_token"]
    assert requests.post(f"{API}/setup/admin", json={**body, "username": "second", "code": config.SETUP_CODE}).status_code == 401
    me = call("GET", "/me").json()
    assert me["portal"] and me["admin"] and not me["database"] and me["organization_id"] is None
    assert call("GET", "/dashboards").status_code == 409


@pytest.mark.parametrize("content, message", [
    (b"-- MySQL dump 10.13\nCREATE TABLE a (b int) ENGINE=InnoDB;", "MySQL"), (b"nothing useful", "not recognized"),
    (b"SQLite format 3\x00" + b"broken" * 500, "cannot be read"), (b"CREATE TABLE a (b int);\n\\! touch /tmp/hacked\n", "psql commands"),
    (b"CREATE TABLE a (b text);\nCOPY a FROM PROGRAM 'id';", "refused"), (b"CREATE TABLE a (b text); INSERT INTO a SELECT pg_read_file('/etc/passwd');", "refused"),
    (b"CREATE TABLE a (b int);\nCOPY a (b) FROM stdin;\n1\n", "refused"), (b"SET search_path = public;\nSELECT 1;", "no table")])
def test_02_bad_files_are_explained(tmp_path, content, message):
    path = tmp_path / "bad.db"
    path.write_bytes(content)
    upload(path)
    assert message in wait("failed")["import"]["error"]


def test_03_sqlite_with_several_organizations(shop):
    upload(shop)
    proposal = wait("review")["import"]["proposal"]
    assert not proposal["single"] and proposal["organization_column"] == "company_id"
    assert [o["name"] for o in proposal["organizations"]] == ["Alpha", 'Beta "quoted", SARL', "Gamma"]
    links = {t["key"]: t["link"] for t in proposal["tables"]}
    assert links == {"public.companies": "column", "public.customers": "column", "public.orders": "column", "public.users": "column",
                     "public.order_lines": "parent", "public.countries": "none"}
    assert next(t for t in proposal["tables"] if t["key"] == "public.users")["hidden_columns"] == ["password_hash"]
    changed = call("POST", "/admin/database/preview", {"single": False, "organization_column": "company_id",
                   "shared_tables": ["public.countries"], "hidden_tables": ["public.users"]}).json()["import"]["proposal"]
    assert {t["key"]: t["link"] for t in changed["tables"]}["public.countries"] == "shared"
    assert call("GET", "/me").json()["database"] is False  # nothing in service before the confirmation
    assert call("POST", "/admin/database/confirm", {"notes": ["Cancelled orders are not counted in sales."]}).status_code == 202
    assert wait("none")["active"]["label"] == "shop.db"


def test_04_types_and_isolation(shop):
    expected = {o: n for o, n in sqlite3.connect(shop).execute("SELECT CompanyId, count(*) FROM Orders GROUP BY 1")}
    source = sqlite3.connect(shop).execute("SELECT round(sum(TotalAmount), 2) FROM Orders WHERE CompanyId = 2").fetchone()[0]
    for org in ("1", "2", "3"):
        view(org)
        conn = db.org_connection(org)
        with conn.cursor() as cur:
            cur.execute("SELECT count(id), count(DISTINCT company_id) FROM orders")
            assert cur.fetchone() == (expected[int(org)], 1)
            cur.execute("SELECT count(l.id) = (SELECT count(*) FROM order_lines) FROM order_lines l JOIN orders o ON o.id = l.order_id")
            assert cur.fetchone()[0]
            if org == "2":
                cur.execute("SELECT sum(total_amount), min(pg_typeof(order_date)::text), min(pg_typeof(total_amount)::text) FROM orders")
                assert [str(v) for v in cur.fetchone()] == [str(source), "date", "numeric"]
                cur.execute("SELECT pg_typeof(is_active)::text, pg_typeof(extra)::text, full_name FROM customers LIMIT 1")
                row = cur.fetchone()
                assert row[:2] == ("boolean", "jsonb") and "l'été\nligne 2" in row[2]
            with pytest.raises(psycopg2.Error):
                cur.execute("SELECT * FROM users")
        conn.close()


def test_05_generated_dashboard_and_accounts():
    token = view("2")
    me = call("GET", "/me", token=token).json()
    assert me["organization"] == 'Beta "quoted", SARL' and me["can_ask"] and me["suggestions"]["fr"]
    boards = call("GET", "/dashboards", token=token).json()
    assert [b["title"] for b in boards] == ["Overview"]
    assert call("POST", f"/dashboards/{boards[0]['id']}/access", token=token).json()["token"]
    assert len(db.active_database()["dashboards"][0]["charts"]) >= 5
    user = {"username": "beta.user", "password": PASSWORD, "organization_id": "2"}
    assert call("POST", "/admin/users", user).status_code == 201
    assert call("POST", "/admin/users", {**user, "username": "nobody", "organization_id": None}).status_code == 422
    login = requests.post(f"{API}/login", json={"username": "beta.user", "password": PASSWORD}).json()["session_token"]
    for method, path, body in (("GET", "/admin/database", None), ("POST", "/admin/database/sample", {}),
                               ("POST", "/view", {"organization_id": "1"}), ("GET", "/admin/users", None)):
        assert call(method, path, body, token=login).status_code == 403
    assert call("PUT", "/admin/database/file", token=login, data=b"x").status_code == 403


def test_05b_update_of_the_same_database_keeps_accounts(shop):
    c = sqlite3.connect(shop)
    c.execute("INSERT INTO Orders VALUES (5000, 2, 1, '2026-12-01', 10, 'new')")
    c.execute("UPDATE Companies SET Name = 'Beta renamed' WHERE Id = 2")
    c.commit()
    upload(shop)
    pending = wait("review")["import"]
    links = {t["key"]: (t["link"], t["hidden"]) for t in pending["proposal"]["tables"]}
    assert links["public.countries"] == ("shared", False) and links["public.users"][1]  # previous choices are kept
    call("POST", "/admin/database/confirm", {"notes": pending["vocabulary"]})
    wait("none")
    user = next(u for u in call("GET", "/admin/users").json() if u["username"] == "beta.user")
    assert user["organization_id"] == "2"
    assert "Beta renamed" in [o["name"] for o in call("GET", "/admin/organizations").json()]
    login = requests.post(f"{API}/login", json={"username": "beta.user", "password": PASSWORD}).json()["session_token"]
    assert call("GET", "/me", token=login).json()["organization"] == "Beta renamed"


def test_06_database_without_organization(tmp_path):
    path = tmp_path / "library.db"
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, category TEXT, price REAL, added DATE);")
    c.executemany("INSERT INTO books VALUES (?, ?, ?, ?, ?)", [(i, f"B{i}", "abc"[i % 3], i / 2, f"2026-0{1 + i % 6}-01") for i in range(1, 61)])
    c.commit()
    c.close()
    upload(path)
    proposal = wait("review")["import"]["proposal"]
    assert proposal["single"] and proposal["tables"][0]["link"] == "single"
    call("POST", "/admin/database/preview", {"single": True, "organization_name": "City library"})
    old = db.active_database()["name"]
    call("POST", "/admin/database/confirm", {"notes": []})
    wait("none")
    assert [o["name"] for o in call("GET", "/admin/organizations").json()] == ["City library"]
    # organization 1 or 2 is not the same one any more: accounts of the old database lose their access
    user = next(u for u in call("GET", "/admin/users").json() if u["username"] == "beta.user")
    assert user["organization_id"] is None and user["role"] == "user"
    login = requests.post(f"{API}/login", json={"username": "beta.user", "password": PASSWORD}).json()["session_token"]
    assert call("GET", "/dashboards", token=login).status_code == 409 and call("GET", "/admin/users", token=login).status_code == 403
    assert call("GET", "/dashboards", token=view("1")).json()
    conn = db.server_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_database WHERE datname = %s", (old,))
        assert cur.fetchone()[0] == 0  # the replaced database is removed
    conn.close()


def test_07_sample_then_postgresql_exports(tmp_path):
    assert call("POST", "/admin/database/sample", {}).status_code == 202
    assert wait("none")["active"]["label"] == "Sample data"
    name = db.active_database()["name"]
    env = {"PGPASSWORD": config.DB_PASSWORD, "PATH": "/usr/bin:/bin"}
    for extension, option in (("dump", "-Fc"), ("sql", "-Fp")):
        path = tmp_path / f"export.{extension}"
        subprocess.run(["pg_dump", option, "-h", config.DB_HOST, "-U", config.DB_USER, "-f", str(path), name], check=True, env=env)
        upload(path)
        proposal = wait("review")["import"]["proposal"]
        assert proposal["organization_column"] == "organization_id" and proposal["organization_count"] == 5
        rows = {t["key"]: t["rows"] for t in proposal["tables"]}
        assert rows["billing.invoices"] == 594 and rows["tasks.tasks"] == 800
        assert next(t for t in proposal["tables"] if t["key"] == "tasks.task_comments")["through"] == "tasks.tasks"
        assert call("POST", "/admin/database/cancel", {}).json()["import"] is None
    assert db.active_database()["name"] == name
