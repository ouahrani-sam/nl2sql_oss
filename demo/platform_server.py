"""DEMO ONLY. Imitates the client's platform: its server signs the organization of the signed-in user
and its page shows the analytics in an iframe. Copy `platform_token` into the real platform.
"""
import html
import os
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import jwt

SECRET = os.environ["PLATFORM_SHARED_SECRET"]
ANALYTICS_URL = os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/")
PEOPLE = {  # in the real platform this comes from the signed-in user, never from the browser
    "sara": {"organization_id": 1, "user_id": "sara", "user_name": "Sara (organization 1)", "can_ask": True},
    "karim": {"organization_id": 2, "user_id": "karim", "user_name": "Karim (organization 2)", "can_ask": True},
    "lina": {"organization_id": 2, "user_id": "lina", "user_name": "Lina (organization 2, dashboards only)", "can_ask": False},
}


def platform_token(user: dict) -> str:
    now = int(time.time())
    return jwt.encode({**user, "aud": "nl2sql-platform", "iat": now, "exp": now + 120, "jti": str(uuid.uuid4())},
                      SECRET, algorithm="HS256")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path != "/":
            return self.send_error(404)
        who = parse_qs(url.query).get("as", ["sara"])[0]
        who = who if who in PEOPLE else "sara"
        links = " ".join(f'<a href="/?as={k}"{" class=on" if k == who else ""}>{html.escape(p["user_name"])}</a>'
                         for k, p in PEOPLE.items())
        page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Demo platform</title>
<style>body{{margin:0;height:100vh;display:flex;flex-direction:column;font:15px system-ui}}
header{{background:#1e293b;color:#fff;padding:12px 20px;display:flex;gap:18px;flex-wrap:wrap}}
a{{color:#cbd5e1}}a.on{{color:#fff;font-weight:700}}iframe{{flex:1;border:0}}</style>
<header><b>Demo platform</b> <span>Signed in as:</span> {links}</header>
<iframe title="Analytics" src="{html.escape(ANALYTICS_URL)}/#platform_token={platform_token(PEOPLE[who])}"></iframe></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page.encode())

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
