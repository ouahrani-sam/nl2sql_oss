"""Sessions. An organization id is only ever read from a token signed by the platform or by this server."""
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

import config
from database import db

PLATFORM_AUDIENCE, SESSION_AUDIENCE = "nl2sql-platform", "nl2sql-session"
PLATFORM_MAX_AGE = 300  # seconds


class AuthError(Exception):
    pass


class Forbidden(Exception):
    pass


def _secret(value, name):
    if len(value) < 32:
        raise RuntimeError(f"{name} must be at least 32 characters")
    return value


def read_platform_token(token: str) -> dict:
    """Token signed by the platform's SERVER for one user. Short-lived and usable once."""
    try:
        claims = jwt.decode(token, _secret(config.PLATFORM_SHARED_SECRET, "PLATFORM_SHARED_SECRET"),
                            algorithms=["HS256"], audience=PLATFORM_AUDIENCE,
                            options={"require": ["exp", "iat", "jti", "organization_id", "user_id"]}, leeway=30)
        org = config.check_org_id(claims["organization_id"])
    except (jwt.PyJWTError, ValueError):
        raise AuthError("Invalid or expired platform token") from None
    if claims["exp"] - claims["iat"] > PLATFORM_MAX_AGE:
        raise AuthError("Platform tokens must expire within 5 minutes")
    db.run("DELETE FROM used_tokens WHERE expires_at < now()")
    if not db.run("INSERT INTO used_tokens VALUES (%s, to_timestamp(%s)) ON CONFLICT DO NOTHING",
                  (str(claims["jti"])[:200], claims["exp"] + 60)):
        raise AuthError("This platform token was already used")
    return {"user_key": f"platform:{claims['user_id']}", "organization_id": org,
            "name": str(claims.get("user_name") or claims["user_id"])[:120],
            "can_ask": claims.get("can_ask") is True, "admin": False}


def create_session(identity: dict) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": identity["user_key"], "org": identity["organization_id"], "name": identity["name"],
                       "ask": identity["can_ask"], "adm": identity["admin"], "aud": SESSION_AUDIENCE, "iat": now,
                       "exp": now + timedelta(minutes=config.SESSION_MINUTES), "jti": secrets.token_hex(8)},
                      _secret(config.SESSION_SECRET, "SESSION_SECRET"), algorithm="HS256")


def read_session(token: str) -> dict:
    try:
        claims = jwt.decode(token, _secret(config.SESSION_SECRET, "SESSION_SECRET"), algorithms=["HS256"],
                            audience=SESSION_AUDIENCE)
    except jwt.PyJWTError:
        raise AuthError("Session expired") from None
    user = {"user_key": claims["sub"], "organization_id": claims["org"], "name": claims["name"],
            "can_ask": claims["ask"], "admin": claims["adm"]}
    if user["user_key"].startswith("local:"):  # a deleted or changed account loses access at once
        row = db.one("SELECT * FROM app_users WHERE username = %s", (user["user_key"][6:],))
        if not row or not config.LOCAL_LOGIN_ENABLED:
            raise AuthError("Session expired")
        portal = row["role"] == "admin" and row["organization_id"] is None
        user.update(organization_id=claims["org"] if portal else row["organization_id"],
                    can_ask=row["can_ask"], admin=row["role"] == "admin", portal=portal)
        if user["organization_id"] is None:
            return {**user, "organization": None, "can_ask": False}
    org = db.one("SELECT name, ask_enabled FROM organizations WHERE id = %s", (user["organization_id"],))
    if not org and user.get("portal"):  # the organization viewed does not exist any more
        return {**user, "organization_id": None, "organization": None, "can_ask": False}
    if not org:
        raise AuthError("Session expired")
    user.update(organization=org["name"], can_ask=user["can_ask"] and org["ask_enabled"])
    return user


def hash_password(password: str) -> str:
    if not 10 <= len(password) <= 72 or len(password.encode()) > 72:
        raise ValueError("The password must contain 10 to 72 characters")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def check_setup_code(code: str, ip: str) -> None:
    key = f"setup|{ip}"
    attempt = db.one("SELECT locked_until > now() AS locked FROM login_attempts WHERE key = %s", (key,))
    if attempt and attempt["locked"]:
        raise AuthError("Too many attempts. Try again later")
    given = code.strip().upper().replace("-", "").replace(" ", "")
    expected = config.SETUP_CODE.upper().replace("-", "")
    if len(expected) < 8 or not hmac.compare_digest(given.encode(), expected.encode()):
        _count_failure(key)
        raise AuthError("Wrong setup code")
    db.run("DELETE FROM login_attempts WHERE key = %s", (key,))


def _count_failure(key: str) -> None:
    db.run("""INSERT INTO login_attempts(key, failures) VALUES (%s, 1) ON CONFLICT (key) DO UPDATE SET
                failures = CASE WHEN login_attempts.locked_until < now() THEN 1 ELSE login_attempts.failures + 1 END,
                locked_until = CASE WHEN login_attempts.locked_until < now() THEN NULL
                  WHEN login_attempts.failures + 1 >= %s THEN now() + make_interval(mins => %s) END""",
           (key, config.LOGIN_MAX_FAILURES, config.LOGIN_LOCK_MINUTES))


_DUMMY = bcrypt.hashpw(b"unused", bcrypt.gensalt()).decode()


def authenticate(username: str, password: str, ip: str) -> dict:
    """Local accounts (administration, or use without a platform)."""
    if not config.LOCAL_LOGIN_ENABLED:
        raise AuthError("Direct sign-in is disabled")
    username = username.strip().lower()
    key = f"{username}|{ip}"[:300]
    attempt = db.one("SELECT locked_until > now() AS locked FROM login_attempts WHERE key = %s", (key,))
    if attempt and attempt["locked"]:
        raise AuthError("Too many attempts. Try again later")
    row = db.one("SELECT * FROM app_users WHERE username = %s", (username,))
    valid = bcrypt.checkpw(password.encode()[:72], (row["password_hash"] if row else _DUMMY).encode())
    if not row or not valid:
        _count_failure(key)
        db.audit("login_failed", user_key=f"local:{username[:80]}")
        raise AuthError("Wrong username or password")
    db.run("DELETE FROM login_attempts WHERE key = %s", (key,))
    return {"user_key": f"local:{username}", "organization_id": row["organization_id"],
            "name": row["full_name"] or username, "can_ask": row["can_ask"], "admin": row["role"] == "admin"}
