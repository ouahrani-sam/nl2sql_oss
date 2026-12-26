"""All configuration comes from the environment (see .env.example)."""
import hashlib
import hmac
import os
import re

from dotenv import load_dotenv

load_dotenv()


def env(name, default=""):
    return os.getenv(name) or default


def env_int(name, default):
    return int(env(name, str(default)))


def env_bool(name, default):
    return env(name, default).strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [x.strip().rstrip("/") for x in env(name, default).split(",") if x.strip()]


# "Superset DB": the replicated platform data (one database, several schemas).
# This account only reads metadata and manages roles/policies. It never runs generated SQL.
# hosted: the administrator gives a database file, kept in the application's own PostgreSQL
# external: an existing PostgreSQL database
DATABASE_MODE = env("DATABASE_MODE", "hosted").lower()
DB_HOST = env("DB_HOST", "localhost")
DB_PORT = env("DB_PORT", "5432")
DB_NAME = env("DB_NAME", "superset_db")
DB_USER = env("DB_USER", "postgres")
DB_PASSWORD = env("DB_PASSWORD")
# Address of the same database as seen from the Superset server
DB_HOST_FROM_SUPERSET = env("DB_HOST_FROM_SUPERSET", DB_HOST)
DB_PORT_FROM_SUPERSET = env("DB_PORT_FROM_SUPERSET", DB_PORT)
DB_APPLY_RLS = env_bool("DB_APPLY_RLS", "true")

# Application state (users, history, dashboards, audit). Kept out of the client's data.
APP_DB_HOST = env("APP_DB_HOST", "localhost")
APP_DB_PORT = env("APP_DB_PORT", "5432")
APP_DB_NAME = env("APP_DB_NAME", "nl2sql_app")
APP_DB_USER = env("APP_DB_USER", "superset")
APP_DB_PASSWORD = env("APP_DB_PASSWORD")

MAX_UPLOAD_MB = env_int("MAX_UPLOAD_MB", 2048)
SAMPLE_DATA = env_bool("SAMPLE_DATA", "false")
IMPORT_ROLE = "nl2sql_import"

# Secrets
SETUP_CODE = env("SETUP_CODE")
SESSION_SECRET = env("SESSION_SECRET")
PLATFORM_SHARED_SECRET = env("PLATFORM_SHARED_SECRET")
ORG_CREDENTIAL_SECRET = env("ORG_CREDENTIAL_SECRET")
SESSION_MINUTES = env_int("SESSION_MINUTES", 60)
LOCAL_LOGIN_ENABLED = env_bool("LOCAL_LOGIN_ENABLED", "true")
LOGIN_MAX_FAILURES = env_int("LOGIN_MAX_FAILURES", 5)
LOGIN_LOCK_MINUTES = env_int("LOGIN_LOCK_MINUTES", 15)

# LLM
OLLAMA_HOST = env("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = env("OLLAMA_MODEL", "qwen2.5-coder:7b")
OLLAMA_NUM_CTX = env_int("OLLAMA_NUM_CTX", 8192)
OLLAMA_TIMEOUT = env_int("OLLAMA_TIMEOUT", 600)
SQL_ATTEMPTS = env_int("SQL_ATTEMPTS", 3)

# Superset
SUPERSET_HOST = env("SUPERSET_HOST", "http://localhost:8088").rstrip("/")
SUPERSET_BROWSER_URL = env("SUPERSET_BROWSER_URL", "http://localhost:8088").rstrip("/")
SUPERSET_ADMIN_USER = env("SUPERSET_ADMIN_USER", "admin")
SUPERSET_ADMIN_PASSWORD = env("SUPERSET_ADMIN_PASSWORD")

# Browser origins
PUBLIC_URL = env("PUBLIC_URL", "http://localhost:8000").rstrip("/")
PLATFORM_ORIGINS = env_list("PLATFORM_ORIGINS")

DATA_MODEL_PATH = env("DATA_MODEL_PATH", "resources/data_model.yaml")  # external mode only
ANSWER_RETENTION_DAYS = env_int("ANSWER_RETENTION_DAYS", 30)
WORKERS = env_int("WORKERS", 2)

ORG_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,40}$")
TENANT_GROUP = "nl2sql_tenant"
ORG_ROLE_PREFIX = "nl2sql_org_"


def check_org_id(value) -> str:
    """Organization ids may be integers, UUIDs or short codes; anything else is refused."""
    value = str(value)
    if not ORG_ID_PATTERN.fullmatch(value):
        raise ValueError("Invalid organization_id")
    return value


def org_role(org_id) -> str:
    return ORG_ROLE_PREFIX + check_org_id(org_id)


def import_secret() -> str:
    return hmac.new(ORG_CREDENTIAL_SECRET.encode(), b"import", hashlib.sha256).hexdigest()


def org_secret(org_id, purpose: str) -> str:
    """Per-organization password, derived so that it never has to be stored."""
    if len(ORG_CREDENTIAL_SECRET) < 32:
        raise RuntimeError("ORG_CREDENTIAL_SECRET must be at least 32 characters")
    message = f"{purpose}:{check_org_id(org_id)}".encode()
    return hmac.new(ORG_CREDENTIAL_SECRET.encode(), message, hashlib.sha256).hexdigest()
