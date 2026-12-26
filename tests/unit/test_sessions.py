import time
import uuid

import jwt
import pytest
from fastapi.testclient import TestClient

import config
from api.app import app
from auth import security


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    used = set()

    def run(sql, args=()):
        if sql.startswith("INSERT INTO used_tokens"):
            fresh = args[0] not in used
            used.add(args[0])
            return int(fresh)
        return 0
    monkeypatch.setattr(security.db, "run", run)
    monkeypatch.setattr(security.db, "one", lambda sql, args=(): {"name": "Org", "ask_enabled": True} if "organizations" in sql else None)


def token(secret=None, **changes):
    now = int(time.time())
    claims = {"organization_id": 1, "user_id": "u", "aud": "nl2sql-platform", "iat": now, "exp": now + 120,
              "jti": str(uuid.uuid4()), **changes}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, secret or config.PLATFORM_SHARED_SECRET, "HS256")


def test_platform_token_gives_the_organization():
    identity = security.read_platform_token(token(organization_id=5, can_ask=True))
    assert identity["organization_id"] == "5" and identity["can_ask"] and not identity["admin"]


@pytest.mark.parametrize("bad", [
    lambda: token("another-secret-of-more-than-32-characters"), lambda: token(exp=int(time.time()) - 100),
    lambda: token(exp=int(time.time()) + 90000), lambda: token(aud="other"), lambda: token(jti=None),
    lambda: token(organization_id="1' OR 1=1"), lambda: token(organization_id=None), lambda: "garbage",
    lambda: jwt.encode({"organization_id": 1}, None, "none")])
def test_bad_platform_tokens(bad):
    with pytest.raises(security.AuthError):
        security.read_platform_token(bad())


def test_platform_token_works_once():
    value = token()
    security.read_platform_token(value)
    with pytest.raises(security.AuthError, match="already used"):
        security.read_platform_token(value)


def test_questions_are_off_unless_explicitly_allowed():
    assert security.read_platform_token(token())["can_ask"] is False
    assert security.read_platform_token(token(can_ask="yes"))["can_ask"] is False


def test_a_platform_token_is_not_a_session_and_the_reverse():
    session = security.create_session(security.read_platform_token(token()))
    assert security.read_session(session)["organization_id"] == "1"
    with pytest.raises(security.AuthError):
        security.read_session(token())
    with pytest.raises(security.AuthError):
        security.read_platform_token(session)


def test_deleted_local_account_loses_its_session():
    session = security.create_session({"user_key": "local:bob", "organization_id": "1", "name": "", "can_ask": True, "admin": True})
    with pytest.raises(security.AuthError):
        security.read_session(session)


def test_api_requires_a_session_and_the_right_role():
    api = TestClient(app)
    paths = [("GET", "/api/me"), ("GET", "/api/dashboards"), ("POST", "/api/dashboards/1/access"), ("GET", "/api/questions"),
             ("GET", "/api/questions/1"), ("GET", "/api/admin/users"), ("GET", "/api/admin/organizations"), ("GET", "/api/admin/audit")]
    session = security.create_session(security.read_platform_token(token()))
    for method, path in paths:
        assert api.request(method, path).status_code == 401, path
        if "/admin/" in path:
            assert api.request(method, path, headers={"Authorization": f"Bearer {session}"}).status_code == 403
    response = api.post("/api/questions", json={"question": "how many?"}, headers={"Authorization": f"Bearer {session}"})
    assert response.status_code == 403  # can_ask is false


def test_page_headers():
    response = TestClient(app).get("/")
    assert response.status_code == 200 and "frame-ancestors 'self'" in response.headers["content-security-policy"]


def test_org_credentials_differ_by_organization_and_purpose():
    assert len({config.org_secret("1", "postgres"), config.org_secret("2", "postgres"), config.org_secret("1", "superset")}) == 3
