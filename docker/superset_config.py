"""Superset runs behind the application. Users only see embedded dashboards and never sign in here."""
import os


def _list(name):
    return [x.strip().rstrip("/") for x in os.getenv(name, "").split(",") if x.strip()]


SQLALCHEMY_DATABASE_URI = os.environ["SUPERSET_METADATA_DB_URI"]
SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]

FEATURE_FLAGS = {"EMBEDDED_SUPERSET": True, "DASHBOARD_RBAC": True, "RLS_IN_SQLLAB": True,
                 "ENABLE_TEMPLATE_PROCESSING": False}
FAB_ADD_SECURITY_API = True

GUEST_ROLE_NAME = "nl2sql_guest"
GUEST_TOKEN_JWT_SECRET = os.environ["SUPERSET_GUEST_TOKEN_SECRET"]
GUEST_TOKEN_JWT_EXP_SECONDS = 300

SQLLAB_TIMEOUT = 60
SUPERSET_WEBSERVER_TIMEOUT = 120
ROW_LIMIT = 5000
SQL_MAX_ROW = 10000

HTTPS = os.getenv("SUPERSET_HTTPS", "false").lower() == "true"
SESSION_COOKIE_SECURE = HTTPS
SESSION_COOKIE_SAMESITE = "None" if HTTPS else "Lax"

# Only the analytics page, itself possibly inside the platform, may display Superset in an iframe
TALISMAN_ENABLED = True
TALISMAN_CONFIG = {
    "content_security_policy": {
        "base-uri": ["'self'"], "default-src": ["'self'"], "img-src": ["'self'", "blob:", "data:"],
        "worker-src": ["'self'", "blob:"], "connect-src": ["'self'"], "object-src": "'none'",
        "style-src": ["'self'", "'unsafe-inline'"], "font-src": ["'self'", "data:"],
        "script-src": ["'self'", "'strict-dynamic'"],
        "frame-ancestors": ["'self'", *_list("PUBLIC_URL"), *_list("PLATFORM_ORIGINS")],
    },
    "content_security_policy_nonce_in": ["script-src"],
    "force_https": False,
    "session_cookie_secure": HTTPS,
    "frame_options": None,
}
