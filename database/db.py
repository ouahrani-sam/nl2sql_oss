"""Connections: the application database, and the client's data in two distinct modes."""
import json
from contextlib import contextmanager

import psycopg2
from psycopg2.extras import Json, RealDictCursor

import config


@contextmanager
def transaction():
    """Application database (users, history, dashboards, audit)."""
    conn = psycopg2.connect(host=config.APP_DB_HOST, port=config.APP_DB_PORT, dbname=config.APP_DB_NAME,
                            user=config.APP_DB_USER, password=config.APP_DB_PASSWORD, connect_timeout=10)
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            yield cur
    finally:
        conn.close()


def one(sql, args=()):
    with transaction() as cur:
        cur.execute(sql, args)
        return cur.fetchone()


def all_rows(sql, args=()):
    with transaction() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def run(sql, args=()):
    with transaction() as cur:
        cur.execute(sql, args)
        return cur.rowcount


def as_json(value):
    return Json(value, dumps=lambda v: json.dumps(v, default=str))


def audit(event, organization_id=None, user_key=None, **details):
    """Never pass passwords or tokens in details."""
    run("INSERT INTO audit_events(event, organization_id, user_key, details) VALUES (%s, %s, %s, %s)",
        (event, organization_id, user_key, as_json(details)))


class NoDatabase(Exception):
    """The administrator has not provided the data yet."""


def get_setting(key):
    row = one("SELECT value FROM settings WHERE key = %s", (key,))
    return row["value"] if row else None


def set_setting(key, value):
    if value is None:
        run("DELETE FROM settings WHERE key = %s", (key,))
    else:
        run("""INSERT INTO settings(key, value) VALUES (%s, %s)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (key, as_json(value)))


def active_database() -> dict:
    """The data in use: {"name", "model", "dashboards", "questions", "notes", "label"...}"""
    active = get_setting("database")
    if not active:
        raise NoDatabase("No database has been installed yet")
    return active


def server_connection(name="postgres", user=None, password=None):
    return psycopg2.connect(host=config.DB_HOST, port=config.DB_PORT, dbname=name, user=user or config.DB_USER,
                            password=password or config.DB_PASSWORD, connect_timeout=10)


def data_admin_connection():
    """Owner account of the client's data: metadata, roles and policies only. Never runs generated SQL."""
    return server_connection(active_database()["name"])


def org_connection(organization_id):
    """Read-only account of ONE organization; PostgreSQL shows it only that organization's rows."""
    conn = server_connection(active_database()["name"], config.org_role(organization_id),
                             config.org_secret(organization_id, "postgres"))
    conn.set_session(readonly=True)
    return conn
