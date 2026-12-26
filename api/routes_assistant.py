"""Choice of the language model by the administrator of the portal."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from api.routes_database import portal_admin
from services import assistant

router = APIRouter(prefix="/api/admin/assistant", tags=["assistant"])


class Model(BaseModel):
    model: str = Field(min_length=2, max_length=120)


@router.get("")
def status(_=Depends(portal_admin)):
    return assistant.status()


@router.post("/choose", status_code=202)
def choose(body: Model, user=Depends(portal_admin)):
    """Downloads the model if needed, tries it, then uses it. Follow with GET."""
    assistant.choose(body.model, user["user_key"])
    return assistant.status()


@router.post("/remove")
def remove(body: Model, user=Depends(portal_admin)):
    assistant.remove(body.model, user["user_key"])
    return assistant.status()
