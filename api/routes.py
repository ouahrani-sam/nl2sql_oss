from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

import config
from auth.security import AuthError, Forbidden, authenticate, check_setup_code, create_session, read_platform_token, read_session
from database import db
from services import organizations, questions

router = APIRouter(prefix="/api")
_bearer = HTTPBearer(auto_error=False)


def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    if not credentials:
        raise AuthError("Sign-in required")
    return read_session(credentials.credentials)


def member(user=Depends(current_user)) -> dict:
    """A user who is looking at one organization."""
    if not user["organization_id"]:
        raise questions.ServiceError("Choose an organization first", 409)
    return user


class PlatformSession(BaseModel):
    platform_token: str = Field(max_length=4000)


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    language: Literal["fr", "en"] = "en"


class ChartChange(BaseModel):
    chart_type: str | None = None
    request: str | None = Field(None, max_length=300)


def _open_session(identity, event):
    if identity["organization_id"]:
        organizations.ensure_ready(identity["organization_id"])
    db.audit(event, identity["organization_id"], identity["user_key"])
    if identity["can_ask"] and identity["organization_id"]:
        questions.warm_up(identity["organization_id"])
    return {"session_token": create_session(identity), "expires_in": config.SESSION_MINUTES * 60}


@router.get("/settings", tags=["session"])
def settings():
    return {"local_login": config.LOCAL_LOGIN_ENABLED, "platform_origins": config.PLATFORM_ORIGINS,
            "needs_admin": config.LOCAL_LOGIN_ENABLED and not has_admin()}


def has_admin() -> bool:
    return bool(db.one("SELECT 1 AS found FROM app_users WHERE role = 'admin' LIMIT 1"))


class FirstAdmin(Login):
    code: str = Field(max_length=100)
    full_name: str = Field("", max_length=120)


@router.post("/setup/admin", tags=["session"])
def first_admin(body: FirstAdmin, request: Request):
    """First start only: creates the administrator of the portal. The code proves access to the server."""
    from api.routes_admin import create_account
    if not config.LOCAL_LOGIN_ENABLED or has_admin():
        raise AuthError("The administrator already exists")
    check_setup_code(body.code, request.client.host if request.client else "-")
    create_account(body.username, body.password, None, body.full_name, "admin")
    return login(Login(username=body.username, password=body.password), request)


class View(BaseModel):
    organization_id: str = Field(max_length=40)


@router.post("/view", tags=["session"])
def view_organization(body: View, user=Depends(current_user)):
    """An administrator of the portal looks at one organization."""
    if not user.get("portal"):
        raise Forbidden("Administrators of the portal only")
    return _open_session({**user, "organization_id": config.check_org_id(body.organization_id), "can_ask": True}, "view")


@router.post("/session", tags=["session"])
def platform_session(body: PlatformSession):
    """Exchanges the token signed by the platform's server for a session limited to its organization."""
    return _open_session(read_platform_token(body.platform_token), "platform_session")


@router.post("/login", tags=["session"])
def login(body: Login, request: Request):
    return _open_session(authenticate(body.username, body.password, request.client.host if request.client else "-"),
                         "login")


@router.get("/me", tags=["session"])
def me(user=Depends(current_user)):
    return {k: user[k] for k in ("name", "organization", "organization_id", "can_ask", "admin")} | {
        "portal": bool(user.get("portal")), "suggestions": (db.get_setting("database") or {}).get("questions") or {},
        "database": bool(db.get_setting("database"))}


@router.get("/dashboards", tags=["dashboards"])
def dashboards(user=Depends(member)):
    return questions.list_dashboards(user)


@router.post("/dashboards/{dashboard_id}/access", tags=["dashboards"])
def dashboard_access(dashboard_id: int, user=Depends(member)):
    """Superset guest token for one dashboard of the user's organization."""
    return questions.dashboard_access(user, dashboard_id)


@router.delete("/dashboards/{dashboard_id}", tags=["dashboards"])
def delete_dashboard(dashboard_id: int, user=Depends(member)):
    """Deletes the user's own dashboard. Ready-made dashboards are refused."""
    questions.delete_dashboard(user, dashboard_id)
    return {"deleted": dashboard_id}


@router.get("/saved-charts", tags=["dashboards"])
def saved_charts(user=Depends(member)):
    return questions.saved_charts(user)


@router.delete("/questions/{question_id}/save", tags=["questions"])
def unsave(question_id: int, user=Depends(member)):
    questions.unsave(user, question_id)
    return {"removed": question_id}


@router.post("/questions", status_code=202, tags=["questions"])
def ask(body: Question, user=Depends(member)):
    """Starts the analysis. Follow it with GET /api/questions/{id}."""
    return questions.submit(user, body.question, body.language)


@router.get("/questions", tags=["questions"])
def history(user=Depends(member)):
    return questions.history(user)


PUBLIC_FIELDS = ("id", "question", "status", "step", "sql", "columns", "rows", "row_count", "truncated", "chart",
                 "summary", "indicators", "dashboard_id", "saved", "error", "timings", "created_at")


def _public(row):
    return {k: row[k] for k in PUBLIC_FIELDS}


@router.get("/questions/{question_id}", tags=["questions"])
def question(question_id: int, user=Depends(member)):
    return _public(questions.get(user, question_id))


@router.post("/questions/{question_id}/chart", tags=["questions"])
def change_chart(question_id: int, body: ChartChange, user=Depends(member)):
    return _public(questions.change_chart(user, question_id, body.chart_type, body.request))


@router.post("/questions/{question_id}/save", tags=["questions"])
def save(question_id: int, user=Depends(member)):
    return _public(questions.save(user, question_id))
