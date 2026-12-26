"""Questions on demo/example_shop.db after dropping it in the page. The figures are compared with the original file.

Run after test_installation.py, whose administrator is used. The example stays installed.
"""
import sqlite3
import time

import pytest
import requests

from tests.live.helpers import API
from tests.live.test_installation import PASSWORD, call, state, upload, view, wait
from pathlib import Path

FILE = Path("demo/example_shop.db")
CASES = {
    "sales_rule": ("1", "fr", "Quel est le total des ventes ?",
                   "SELECT sum(TotalAmount) FROM Orders WHERE CompanyId = 1 AND Status <> 'cancelled'"),
    "top": ("1", "en", "Top 3 customers by number of orders",
            "SELECT count(*) FROM Orders WHERE CompanyId = 1 AND Status <> 'cancelled' GROUP BY CustomerId ORDER BY 1 DESC LIMIT 3"),
    "no_cents": ("1", "en", "Total sales per month in 2026",
                 "SELECT sum(TotalAmount) FROM Orders WHERE CompanyId = 1 AND Status <> 'cancelled' AND OrderDate LIKE '2026-%' "
                 "GROUP BY substr(OrderDate, 1, 7)"),
    "json": ("1", "fr", "Retard moyen des livraisons en minutes",
             "SELECT avg(json_extract(i.value, '$.value')) FROM Tasks t, json_each(t.Items) i "
             "WHERE t.CompanyId = 1 AND json_extract(i.value, '$.key') = 'delay_minutes'"),
    "parent": ("1", "en", "Quantity sold by product category",
               "SELECT sum(l.Quantity) FROM OrderLines l JOIN Orders o ON o.Id = l.OrderId JOIN Products p ON p.Id = l.ProductId "
               "WHERE o.CompanyId = 1 AND o.Status <> 'cancelled' GROUP BY p.Category"),
}


@pytest.fixture(scope="module", autouse=True)
def installed():
    response = requests.post(f"{API}/login", json={"username": "owner", "password": PASSWORD})
    assert response.status_code == 200, "Run test_installation.py first"
    state["admin"] = response.json()["session_token"]
    upload(FILE)
    wait("review")
    call("POST", "/admin/database/preview", {"shared_tables": ["public.currencies"]})
    call("POST", "/admin/database/confirm", {"notes": ["Sales and orders never include cancelled orders: status <> 'cancelled'."]})
    wait("none")


@pytest.mark.parametrize("name", CASES)
def test_figures_match_the_file(name):
    org, language, question, sql = CASES[name]
    token = view(org)
    number = call("POST", "/questions", {"question": question, "language": language}, token=token).json()["id"]
    for _ in range(600):
        row = call("GET", f"/questions/{number}", token=token).json()
        if row["status"] in ("done", "failed"):
            break
        time.sleep(1)
    print(f"\n{name}: {row['timings']}\n{row['sql']}\n{row['summary']}\n{row['chart']}")
    assert row["status"] == "done", row["error"]
    values = {round(float(v), 1) for r in row["rows"] for v in r.values() if isinstance(v, (int, float))}
    expected = {round(v, 1) for (v,) in sqlite3.connect(f"file:{FILE}?mode=ro&immutable=1", uri=True).execute(sql)}
    assert expected <= values, f"missing {expected - values}: {row['rows'][:8]}"
