"""Installation of the database by the administrator."""
import os
import tempfile

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import config
from api.routes import current_user
from auth.security import Forbidden
from services import installation
from services.questions import ServiceError


def portal_admin(user=Depends(current_user)):
    if not user.get("portal"):
        raise Forbidden("Administrators of the portal only")
    return user


router = APIRouter(prefix="/api/admin/database", tags=["database"])


class Choices(BaseModel):
    single: bool | None = None
    organization_name: str | None = Field(None, max_length=120)
    organization_column: str | None = Field(None, max_length=100)
    shared_tables: list[str] = Field([], max_length=2000)
    hidden_tables: list[str] = Field([], max_length=2000)
    hidden_columns: list[str] = Field([], max_length=2000)


class Confirmation(BaseModel):
    notes: list[str] = Field([], max_length=100)


@router.get("")
def status(_=Depends(portal_admin)):
    return installation.status()


@router.put("/file", status_code=202)
async def upload(request: Request, filename: str = "database", user=Depends(portal_admin)):
    """Body: the file itself. SQLite (.db) or PostgreSQL export (.sql, .dump)."""
    installation.require_hosted()
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    handle, path = tempfile.mkstemp(prefix="nl2sql_")
    size = 0
    try:
        with os.fdopen(handle, "wb") as target:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise ServiceError(f"The file is larger than {config.MAX_UPLOAD_MB} MB (MAX_UPLOAD_MB in .env)", 413)
                await run_in_threadpool(target.write, chunk)
        await run_in_threadpool(installation.start_import, path, os.path.basename(filename)[:120], user["user_key"])
    except BaseException:
        if os.path.exists(path):
            os.unlink(path)
        raise
    return {"received": size}


@router.post("/sample", status_code=202)
def sample(user=Depends(portal_admin)):
    installation.start_sample(user["user_key"])
    return installation.status()


@router.post("/preview")
def preview(body: Choices, _=Depends(portal_admin)):
    """Shows the effect of the administrator's choices. Nothing is put in service."""
    return installation.preview(body.model_dump())


@router.post("/confirm", status_code=202)
def confirm(body: Confirmation, user=Depends(portal_admin)):
    installation.confirm(body.notes, user["user_key"])
    return installation.status()


@router.post("/cancel")
def cancel(_=Depends(portal_admin)):
    installation.cancel()
    return installation.status()
