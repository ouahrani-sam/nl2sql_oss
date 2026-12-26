"""What a user can do with an answer, and what other users cannot."""
import pytest

from tests.live.helpers import Client


@pytest.fixture(scope="module")
def owner():
    return Client(1, user="owner")


@pytest.fixture(scope="module")
def answer(owner):
    row = owner.ask("Number of tickets by priority")
    assert row["status"] == "done", row["error"]
    return row


def test_answer_belongs_to_its_author(answer):
    for other in (Client(1, user="colleague"), Client(2, user="owner")):
        assert other.call("GET", f"/questions/{answer['id']}").status_code == 404
        assert other.call("POST", f"/questions/{answer['id']}/save", {}).status_code == 404
        assert other.call("POST", f"/questions/{answer['id']}/chart", {"chart_type": "bar"}).status_code == 404
        assert other.call("POST", f"/dashboards/{answer['dashboard_id']}/access").status_code == 404


def test_chart_can_be_changed(owner, answer):
    path = f"/questions/{answer['id']}/chart"
    for kind in ("pie", "table", "bar"):
        assert owner.call("POST", path, {"chart_type": kind}).json()["chart"]["chart_type"] == kind
    assert owner.call("POST", path, {"chart_type": "big_number"}).status_code == 422  # several values
    assert owner.call("POST", path, {"chart_type": "invented"}).status_code == 422
    changed = owner.call("POST", path, {"request": "make it a donut"})
    assert changed.status_code == 200 and changed.json()["chart"]["chart_type"] == "pie", changed.text


def test_save(owner, answer):
    before = [d for d in owner.call("GET", "/dashboards").json() if d["kind"] == "saved"]
    assert owner.call("POST", f"/questions/{answer['id']}/save", {}).json()["saved"]
    assert owner.call("POST", f"/questions/{answer['id']}/save", {}).status_code == 200  # no duplicate
    after = [d for d in owner.call("GET", "/dashboards").json() if d["kind"] == "saved"]
    assert len(before) <= 1 and len(after) == 1
    assert owner.call("POST", f"/dashboards/{after[0]['id']}/access").json()["token"]
    assert not [d for d in Client(1, user="colleague").call("GET", "/dashboards").json() if d["kind"] == "saved"]


def test_delete_saved_charts_but_never_ready_dashboards(owner, answer):
    colleague = Client(1, user="colleague")
    boards = owner.call("GET", "/dashboards").json()
    mine = next(d for d in boards if d["kind"] == "saved")
    for ready in (d for d in boards if d["kind"] == "ready"):
        assert owner.call("DELETE", f"/dashboards/{ready['id']}").status_code == 403
    assert colleague.call("DELETE", f"/dashboards/{mine['id']}").status_code == 404
    assert colleague.call("DELETE", f"/questions/{answer['id']}/save").status_code == 404
    assert answer["id"] in [c["question_id"] for c in owner.call("GET", "/saved-charts").json()]
    assert owner.call("DELETE", f"/questions/{answer['id']}/save").status_code == 200
    assert answer["id"] not in [c["question_id"] for c in owner.call("GET", "/saved-charts").json()]
    kept = owner.call("GET", f"/questions/{answer['id']}").json()
    assert not kept["saved"] and owner.call("POST", f"/dashboards/{kept['dashboard_id']}/access").json()["token"]
    assert owner.call("POST", f"/questions/{answer['id']}/save", {}).json()["saved"]  # can be saved again
    mine = next(d for d in owner.call("GET", "/dashboards").json() if d["kind"] == "saved")
    assert owner.call("DELETE", f"/dashboards/{mine['id']}").status_code == 200
    left = owner.call("GET", "/dashboards").json()
    assert {d["kind"] for d in left} == {"ready"} and len(left) == len(boards) - 1
    assert owner.call("GET", "/saved-charts").json() == []


def test_input_limits(owner):
    assert owner.call("POST", "/questions", {"question": "x" * 2000}).status_code == 422
    assert owner.call("POST", "/questions", {"question": "a"}).status_code == 422
