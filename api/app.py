import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import config
from api import routes, routes_admin, routes_assistant, routes_database
from auth.security import AuthError, Forbidden
from database.db import NoDatabase
from execution.superset_client import SupersetError
from services import assistant, installation, questions
from services.organizations import UnknownOrganization

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("nl2sql")
FRONTEND = Path(__file__).parent.parent / "frontend"


@asynccontextmanager
async def lifespan(_):
    questions.fail_interrupted()
    installation.recover()
    assistant.install_at_start()
    yield


app = FastAPI(title="NL2SQL Analytics", version="1.0.0", lifespan=lifespan, docs_url="/api/docs",
              openapi_url="/api/openapi.json", redoc_url=None)
app.include_router(routes.router)
app.include_router(routes_admin.router)
app.include_router(routes_database.router)
app.include_router(routes_assistant.router)


def _error(status):
    async def handler(_, error):
        return JSONResponse({"detail": str(error)}, status_code=status)
    return handler


app.add_exception_handler(AuthError, _error(401))
app.add_exception_handler(Forbidden, _error(403))
app.add_exception_handler(UnknownOrganization, _error(403))
app.add_exception_handler(NoDatabase, _error(409))
app.add_exception_handler(ValueError, _error(422))


@app.exception_handler(questions.ServiceError)
async def service_error(_, error):
    return JSONResponse({"detail": str(error)}, status_code=error.status)


@app.exception_handler(SupersetError)
async def superset_error(_, error):
    log.error("Superset: %s", error)
    return JSONResponse({"detail": "The analytics server is unavailable. Please try again later."}, status_code=502)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path.startswith("/api/docs"):
        return response
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
    ancestors = " ".join(["'self'", *config.PLATFORM_ORIGINS])
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; "
        f"base-uri 'self'; frame-src {config.SUPERSET_BROWSER_URL}; frame-ancestors {ancestors}")
    return response


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


app.mount("/static", StaticFiles(directory=FRONTEND / "static"), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND / "index.html")
