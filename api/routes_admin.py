"""Administration of the application, for local accounts with the admin role."""
import re
from typing import Literal

import psycopg2.errors
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

import config
from api.routes import current_user
from auth.security import Forbidden, hash_password
from database import db, isolation
from schema.data_model import current_data_model
from services import catalog, organizations
from services.questions import ServiceError


def admin(user=Depends(current_user)):
    if not user["admin"]:
        raise Forbidden("Administrators only")
    return user


router = APIRouter(prefix="/api/admin", tags=["administration"])


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str
    full_name: str = Field("", max_length=120)
    role: Literal["admin", "user"] = "user"
    organization_id: str | None = None  # empty: administrator of the whole portal
    can_ask: bool = True


class OrganizationUpdate(BaseModel):
    ask_enabled: bool


@router.get("/organizations")
def list_organizations(_=Depends(admin)):
    known = {r["id"]: r for r in db.all_rows("SELECT id, name, ask_enabled, provisioned_at FROM organizations")}
    names = isolation.organization_names(current_data_model())
    for org_id, name in names.items():
        known.setdefault(org_id, {"id": org_id, "ask_enabled": True, "provisioned_at": None})["name"] = name
    return sorted((o for o in known.values() if o["id"] in names), key=lambda o: o["name"])


@router.post("/organizations/{organization_id}/prepare")
def prepare(organization_id: str, user=Depends(admin)):
    """Creates or rebuilds the roles, the connection and the ready-made dashboards."""
    catalog.clear()
    organizations.ensure_ready(organization_id, force=True)
    db.audit("organization_rebuilt", organization_id, user["user_key"])
    return {"prepared": organization_id}


@router.patch("/organizations/{organization_id}")
def update(organization_id: str, body: OrganizationUpdate, user=Depends(admin)):
    if not db.run("UPDATE organizations SET ask_enabled = %s WHERE id = %s", (body.ask_enabled, organization_id)):
        raise ServiceError("Prepare this organization first", 409)
    db.audit("questions_enabled" if body.ask_enabled else "questions_disabled", organization_id, user["user_key"])
    return {"ask_enabled": body.ask_enabled}


@router.get("/users")
def list_users(_=Depends(admin)):
    return db.all_rows("""SELECT u.id, u.username, u.full_name, u.role, u.can_ask, u.organization_id, o.name AS organization
                          FROM app_users u LEFT JOIN organizations o ON o.id = u.organization_id ORDER BY u.username""")


def create_account(username, password, organization_id, full_name="", role="user", can_ask=True):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9._@-]{3,80}", username):
        raise ServiceError("The username may contain letters, digits and . _ @ -", 422)
    if organization_id:
        organizations.ensure_ready(config.check_org_id(organization_id))
    elif role != "admin":
        raise ServiceError("Choose an organization for this user", 422)
    try:
        db.run("""INSERT INTO app_users(username, password_hash, full_name, role, organization_id, can_ask)
                  VALUES (%s, %s, %s, %s, %s, %s)""",
               (username, hash_password(password), full_name, role, organization_id or None, can_ask))
    except psycopg2.errors.UniqueViolation:
        raise ServiceError("This username already exists", 409) from None


@router.post("/users", status_code=201)
def create_user(body: UserCreate, user=Depends(admin)):
    create_account(**body.model_dump())
    db.audit("user_created", body.organization_id, user["user_key"], username=body.username, role=body.role)
    return {"created": body.username}


@router.delete("/users/{user_id}")
def delete_user(user_id: int, user=Depends(admin)):
    row = db.one("SELECT username, organization_id FROM app_users WHERE id = %s", (user_id,))
    if not row:
        raise ServiceError("User not found", 404)
    if f"local:{row['username']}" == user["user_key"]:
        raise ServiceError("You cannot delete your own account", 409)
    db.run("DELETE FROM app_users WHERE id = %s", (user_id,))
    db.audit("user_deleted", row["organization_id"], user["user_key"], username=row["username"])
    return {"deleted": row["username"]}


@router.get("/audit")
def audit(limit: int = 100, _=Depends(admin)):
    return db.all_rows("SELECT * FROM audit_events ORDER BY id DESC LIMIT %s", (min(max(limit, 1), 500),))
