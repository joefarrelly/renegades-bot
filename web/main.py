from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from shared.database import create_tables
from web.config import settings
from web.routers import auth, mounts, roster, setup

app = FastAPI(title="RenegadesBot Admin", docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key)
app.mount("/static", StaticFiles(directory="web/static"), name="static")

app.include_router(auth.router)
app.include_router(mounts.router)
app.include_router(roster.router)
app.include_router(setup.router)

templates = Jinja2Templates(directory="web/templates")


@app.on_event("startup")
async def startup() -> None:
    await create_tables()


@app.get("/", response_class=HTMLResponse, response_model=None)
async def index(request: Request) -> RedirectResponse | HTMLResponse:
    user = request.session.get("user")
    if not user:
        return RedirectResponse(url="/login")
    return templates.TemplateResponse("index.html", {"request": request, "user": user})


@app.get("/unauthorized", response_class=HTMLResponse)
async def unauthorized(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        "unauthorized.html", {"request": request}, status_code=403
    )
