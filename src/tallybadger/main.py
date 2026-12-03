"""FastAPI application entrypoint."""

import argparse
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from tallybadger import __version__, tls
from tallybadger.api.routes import (
    auth,
    backup,
    cel_rule_sets,
    cheque_register_filter_presets,
    cheques,
    date_range,
    health,
    import_csv,
    import_rules_cel,
    import_templates,
    journal_entry_filter_presets,
    ledger,
    reports,
    scanner,
    security_settings,
    users,
)
from tallybadger.auth.access import (
    REQUIRE_PUBLIC,
    REQUIRE_SIGNED_IN,
    AccessRefused,
    InvalidApiKey,
    SignInRequired,
)
from tallybadger.auth.api_keys import ApiKeySecretError
from tallybadger.auth.service import get_auth_service
from tallybadger.core.config import get_settings
from tallybadger.core.forwarded import ForwardedByOneProxy

logger = logging.getLogger(__name__)


def root() -> dict[str, str]:
    return {
        "app": "TallyBadger",
        "detail": "API is up. Ledger and property routes will mount here.",
    }


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    secret = get_settings().service_api_key
    if secret:
        auth_service = app.dependency_overrides.get(get_auth_service, get_auth_service)()
        try:
            await run_in_threadpool(auth_service.ensure_system_key, secret)
        except ApiKeySecretError as exc:
            logger.error("TALLYBADGER_SERVICE_API_KEY is unusable: %s", exc)
    else:
        logger.warning("TALLYBADGER_SERVICE_API_KEY is not set; the backup service cannot sign in.")
    yield


def create_app(ui_dir: Path | None = None) -> FastAPI:
    app = FastAPI(
        lifespan=_lifespan,
        title="TallyBadger",
        description="Double-entry accounting API for small rental portfolios.",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    settings = get_settings()
    if settings.tls == "proxy":
        app.add_middleware(ForwardedByOneProxy)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.resolved_cors_allowed_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth.router)
    app.include_router(backup.router)
    app.include_router(cheques.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(cheque_register_filter_presets.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(date_range.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(health.router, dependencies=REQUIRE_PUBLIC)
    app.include_router(import_rules_cel.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(cel_rule_sets.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(import_templates.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(import_csv.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(journal_entry_filter_presets.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(ledger.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(reports.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(scanner.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(security_settings.router, dependencies=REQUIRE_SIGNED_IN)
    app.include_router(users.router)

    @app.exception_handler(SignInRequired)
    def _sign_in_required(_: Request, exc: SignInRequired) -> JSONResponse:
        return JSONResponse(
            {"detail": "Sign in required.", "users_exist": exc.users_exist}, status_code=401,
        )

    @app.exception_handler(InvalidApiKey)
    def _invalid_api_key(_: Request, __: InvalidApiKey) -> JSONResponse:
        return JSONResponse(
            {"detail": "Invalid API key: unknown, revoked or expired."}, status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(AccessRefused)
    def _access_refused(_: Request, exc: AccessRefused) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=403)

    @app.get("/openapi.json", include_in_schema=False, dependencies=REQUIRE_SIGNED_IN)
    def openapi() -> JSONResponse:
        return JSONResponse(app.openapi())

    @app.get("/docs", include_in_schema=False, dependencies=REQUIRE_SIGNED_IN)
    def docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title="TallyBadger API")

    if ui_dir is not None and (ui_dir / "index.html").is_file():
        index = ui_dir / "index.html"

        @app.get("/", include_in_schema=False, dependencies=REQUIRE_PUBLIC)
        def ui_index() -> FileResponse:
            return FileResponse(index, media_type="text/html")

        assets = ui_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="ui-assets")
    else:
        app.get("/", dependencies=REQUIRE_PUBLIC)(root)

    return app


app = create_app(get_settings().ui_dir)


def run(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for `tallybadger-api` (used by Docker); serves HTTPS unless TALLYBADGER_TLS says otherwise."""
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="tallybadger-api")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=settings.port)
    args = parser.parse_args(argv)
    options: dict[str, object] = {}
    if settings.tls == "off" and settings.instance_kind == "prod":
        raise SystemExit(
            "TALLYBADGER_TLS=off is for development only and is refused on a Prod Instance; "
            "use native or proxy."
        )
    if settings.tls == "native":
        try:
            message = tls.ensure_certificate(
                settings.tls_dir, tls.configured_sans(settings.tls_sans),
            )
        except tls.CertificateError as exc:
            raise SystemExit(str(exc)) from exc
        if message:
            print(message, flush=True)
        options = {
            "ssl_certfile": str(settings.tls_dir / tls.CERT_NAME),
            "ssl_keyfile": str(settings.tls_dir / tls.KEY_NAME),
        }
    uvicorn.run(
        "tallybadger.main:app",
        host=args.host,
        port=args.port,
        factory=False,
        proxy_headers=False,
        **options,
    )


if __name__ == "__main__":
    run()
