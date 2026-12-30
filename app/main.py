"""The website."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app import admin, api, db, numbers, web
from app.config import get_settings
from app.limits import Limit, caller

CSP = ("default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; script-src 'self'; "
       "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
MESSAGES = {404: "There is no page here.", 429: "Too many requests. Please wait a moment."}


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.wait_for_db()
    db.migrate()
    stop = Event()
    if get_settings().find_numbers:
        Thread(target=numbers.run, args=(stop,), daemon=True).start()
    yield
    stop.set()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.page_limit = Limit(settings.pages_per_minute, 60)
    app.state.api_limit = Limit(settings.api_per_hour, 3600)
    app.state.lookup_limit = Limit(settings.lookups_per_minute, 60)
    app.state.sign_in_limit = Limit(settings.sign_in_per_hour, 3600)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        request.state.caller = caller(request.client.host if request.client else "")
        if path == "/healthz":  # the server asks for this every 30 seconds
            for limit in (app.state.page_limit, app.state.api_limit, app.state.lookup_limit,
                          app.state.sign_in_limit):
                limit.forget()
        free = path.startswith("/static/") or path == "/healthz"
        if not free and (wait := app.state.page_limit.wait(request.state.caller)):
            response = PlainTextResponse(MESSAGES[429], 429, {"Retry-After": str(wait)})
        elif request.method == "POST" and request.headers.get("origin") != settings.origin:
            response = PlainTextResponse("This request came from another website.", 403)
        else:
            response = await call_next(request)
        # Swagger UI has its icons inside its style sheet.
        response.headers["Content-Security-Policy"] = (
            CSP.replace("img-src 'self'", "img-src 'self' data:") if path == "/api/try" else CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=()"
        response.headers["Cross-Origin-Resource-Policy"] = (
            "cross-origin" if path.startswith("/api/v1/") else "same-origin")
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
        if path.startswith("/api/v1/"):  # other websites may use it too
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Expose-Headers"] = "ETag, Retry-After"
        if path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=3600"
        elif path.startswith("/admin") or "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store" if path.startswith("/admin") else "no-cache"
        if not settings.allow_search_engines:
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    @app.exception_handler(HTTPException)
    async def failed(request: Request, exc: HTTPException):
        if exc.status_code == 303:
            return PlainTextResponse("", 303, exc.headers)
        said = exc.detail if exc.detail != "Not Found" else MESSAGES[404]
        if (request.url.path.startswith("/api/")
                or request.headers.get("content-type", "").startswith("application/json")):
            return JSONResponse({"detail": said}, exc.status_code, exc.headers)
        response = web.page(request, "error.html", exc.status_code, message=said)
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/"):
            wrong = sorted({str(e["loc"][1]) for e in exc.errors() if len(e["loc"]) > 1})
            return JSONResponse({"detail": f"Not a valid value: {', '.join(wrong)}"}, 422)
        return web.page(request, "error.html", 422, message="Something in this request is missing or wrong.")

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), "static")
    app.include_router(web.router)
    app.include_router(api.router)
    app.include_router(admin.public)
    app.include_router(admin.private)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Behind Caddy, FORWARDED_ALLOW_IPS says whose word to take for a visitor's address.
    uvicorn.run(create_app, factory=True, host=os.environ.get("HOST", "0.0.0.0"),
                port=int(os.environ.get("PORT", "8000")), access_log=False, server_header=False)
