from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from bot.qe_run_control import reap_orphaned_runs as reap_qe_runs
from bot.raidbots_run_control import reap_orphaned_runs as reap_raidbots_runs
from shared.database import AsyncSessionLocal
from web.config import settings
from web.deps import get_effective_user
from web.routers import (
    admin,
    auth,
    boes,
    checks,
    logs,
    raid,
    surveys,
)
from web.routers import settings as settings_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Reaps any Raidbots/QE Live automation run left `status="running"` from before this
    process started -- see bot.raidbots_run_control.reap_orphaned_runs's docstring for why such a
    row is guaranteed orphaned rather than genuinely still in progress.
    """
    async with AsyncSessionLocal() as session:
        await reap_raidbots_runs(session)
        await reap_qe_runs(session)
    yield


app = FastAPI(
    title="RenegadesBot Admin", docs_url=None, redoc_url=None, lifespan=lifespan
)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key)
# The /logs/ pull-page tab fragments are large repetitive HTML (a heavy pull's Details/Player
# fragment is multi-MB); gzip takes them to a couple hundred KB on the wire, and helps every
# other page too.
app.add_middleware(GZipMiddleware, minimum_size=1000)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(surveys.router)
app.include_router(boes.router)
app.include_router(checks.router)
app.include_router(logs.router)
app.include_router(raid.router)
app.include_router(settings_router.router)

app.mount("/static", StaticFiles(directory="web/static"), name="static")

templates = Jinja2Templates(directory="web/templates")


@app.exception_handler(401)
async def redirect_unauthenticated(
    request: Request, exc: HTTPException
) -> RedirectResponse:
    return RedirectResponse(url="/")


@app.exception_handler(403)
async def forbidden(request: Request, exc: HTTPException) -> HTMLResponse:
    return templates.TemplateResponse(
        "unauthorized.html", {"request": request}, status_code=403
    )


@app.exception_handler(404)
async def not_found(request: Request, exc: HTTPException) -> HTMLResponse:
    return templates.TemplateResponse(
        "not_found.html", {"request": request}, status_code=404
    )


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception) -> HTMLResponse:
    return templates.TemplateResponse(
        "server_error.html", {"request": request}, status_code=500
    )


@app.get("/", response_class=HTMLResponse, response_model=None)
async def index(request: Request) -> RedirectResponse | HTMLResponse:
    user = get_effective_user(request)
    if not user:
        return RedirectResponse(url="/login")
    return templates.TemplateResponse("index.html", {"request": request, "user": user})


@app.get("/unauthorized", response_class=HTMLResponse)
async def unauthorized(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        "unauthorized.html", {"request": request}, status_code=403
    )


# Some browsers/crawlers request this well-known path directly regardless of base.html's
# <link rel="icon">, which otherwise 404s and shows up as a console error.
@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> RedirectResponse:
    return RedirectResponse(url="/static/favicon.svg")
