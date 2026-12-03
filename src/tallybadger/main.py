"""FastAPI application entrypoint."""

import argparse
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from tallybadger import __version__, tls
from tallybadger.api.routes import (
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
)
from tallybadger.core.config import get_settings
from tallybadger.core.forwarded import ForwardedByOneProxy

def root() -> dict[str, str]:
    return {
        "app": "TallyBadger",
        "detail": "API is up. Ledger and property routes will mount here.",
    }


def create_app(ui_dir: Path | None = None) -> FastAPI:
    app = FastAPI(
        title="TallyBadger",
        description="Double-entry accounting API for small rental portfolios.",
        version=__version__,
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

    app.include_router(backup.router)
    app.include_router(cheques.router)
    app.include_router(cheque_register_filter_presets.router)
    app.include_router(date_range.router)
    app.include_router(health.router)
    app.include_router(import_rules_cel.router)
    app.include_router(cel_rule_sets.router)
    app.include_router(import_templates.router)
    app.include_router(import_csv.router)
    app.include_router(journal_entry_filter_presets.router)
    app.include_router(ledger.router)
    app.include_router(reports.router)
    app.include_router(scanner.router)

    if ui_dir is not None and (ui_dir / "index.html").is_file():
        index = ui_dir / "index.html"

        @app.get("/", include_in_schema=False)
        def ui_index() -> FileResponse:
            return FileResponse(index, media_type="text/html")

        assets = ui_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="ui-assets")
    else:
        app.get("/")(root)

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
