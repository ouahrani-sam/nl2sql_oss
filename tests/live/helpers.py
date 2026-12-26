"""Live tests run inside the Compose network against the demo stack (see docs/TESTING.md)."""
import time
import uuid

import jwt
import requests

import config
from database import db

API = "http://app:8000/api"


def platform_token(org, can_ask=True, user="live-test", **changes):
    now = int(time.time())
    return jwt.encode({"organization_id": org, "user_id": user, "user_name": user, "can_ask": can_ask,
                       "aud": "nl2sql-platform", "iat": now, "exp": now + 120, "jti": str(uuid.uuid4()), **changes},
                      config.PLATFORM_SHARED_SECRET, "HS256")


class Client:
    def __init__(self, org, **kwargs):
        response = requests.post(f"{API}/session", json={"platform_token": platform_token(org, **kwargs)}, timeout=120)
        response.raise_for_status()
        self.headers = {"Authorization": f"Bearer {response.json()['session_token']}"}

    def call(self, method, path, body=None):
        return requests.request(method, API + path, json=body, headers=self.headers, timeout=120)

    def ask(self, question, language="en", timeout=600):
        response = self.call("POST", "/questions", {"question": question, "language": language})
        response.raise_for_status()
        end = time.time() + timeout
        while time.time() < end:
            row = self.call("GET", f"/questions/{response.json()['id']}").json()
            if row["status"] in ("done", "failed"):
                return row
            time.sleep(1)
        raise TimeoutError(question)


def reference(sql, *args):
    """Expected values, read directly with the owner account."""
    conn = db.data_admin_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()
