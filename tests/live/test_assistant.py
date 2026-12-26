"""Choice of the model by the administrator. Downloads small models: needs OLLAMA_MODEL=qwen2.5-coder:0.5b in .env."""
import time

import pytest
import requests

import config
from tests.live.helpers import API, Client
from tests.live.test_installation import PASSWORD, call, state

FIRST, SECOND = "qwen2.5-coder:0.5b", "qwen2.5-coder:1.5b"


@pytest.fixture(scope="module", autouse=True)
def administrator():
    assert config.OLLAMA_MODEL == FIRST
    body = {"username": "owner", "password": PASSWORD}
    response = requests.post(f"{API}/setup/admin", json={**body, "code": config.SETUP_CODE})
    if not response.ok:
        response = requests.post(f"{API}/login", json=body)
    state["admin"] = response.json()["session_token"]


def wait(condition, minutes=8):
    seen = []
    for _ in range(minutes * 60):
        s = call("GET", "/admin/assistant").json()
        seen.append((s["job"]["state"], s["job"].get("percent")))
        if condition(s):
            return s, seen
        time.sleep(1)
    raise TimeoutError(s)


def test_first_model_is_downloaded_without_help():
    s, _ = wait(lambda s: s["ready"] and s["job"]["state"] == "idle")
    assert s["model"] == FIRST and s["reachable"]


def test_wrong_names_keep_the_current_model():
    assert call("POST", "/admin/assistant/choose", {"model": "../../etc"}).status_code == 422
    assert call("POST", "/admin/assistant/choose", {"model": "this-model-does-not-exist-42:7b"}).status_code == 202
    s, _ = wait(lambda s: s["job"]["state"] == "failed")
    assert "does not exist" in s["job"]["error"] and s["model"] == FIRST


def test_another_model_is_downloaded_tried_and_used():
    assert call("POST", "/admin/assistant/choose", {"model": SECOND}).status_code == 202
    assert call("POST", "/admin/assistant/choose", {"model": FIRST}).status_code == 422  # one at a time
    s, seen = wait(lambda s: s["model"] == SECOND and s["job"]["state"] == "idle")
    assert s["ready"] and any(state == "downloading" for state, _ in seen)
    assert s["gpu_percent"] is not None  # it was loaded to be tried
    assert call("POST", "/admin/assistant/remove", {"model": SECOND}).status_code == 422
    after = call("POST", "/admin/assistant/remove", {"model": FIRST}).json()
    assert FIRST not in [m["name"] for m in after["installed"]]


def test_questions_use_the_chosen_model():
    row = Client(1).ask("How many customers do we have?")
    assert row["status"] in ("done", "failed") and "unavailable" not in (row["error"] or "")


def test_only_the_portal_administrator_can_choose():
    client = Client(1)
    assert client.call("GET", "/admin/assistant").status_code == 403
    assert client.call("POST", "/admin/assistant/choose", {"model": FIRST}).status_code == 403
