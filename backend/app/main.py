"""API application: health check, authentication, user management, tickets and dashboard.

Runs as a single process (the rate limits are held in memory).
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import http, web
from app.audit import AuditLog
from app.auth.dependencies import address_report
from app.auth.passwords import PasswordService
from app.auth.rate_limit import RateLimits
from app.auth.router import router as auth_router
from app.config import Settings, load_settings
from app.dashboard.router import router as dashboard_router
from app.db.runtime import create_app_engine, require_defined_target, session_factory
from app.tickets.router import router as tickets_router
from app.users.router import router as users_router


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Startup fails if the configuration is invalid."""
    settings = settings or load_settings()
    engine = create_app_engine(settings)  # connects only when first needed, and is checked then

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        require_defined_target(settings.app_env)  # refuse to start without a database target
        app.state.audit.check()  # refuse to start if administrator actions cannot be recorded
        yield
        engine.dispose()

    docs = settings.api_docs_enabled
    app = FastAPI(
        title="NEXORA IT API",
        version="0.0.0",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.audit = AuditLog(settings.audit_log_dir)
    app.state.engine = engine
    app.state.db = session_factory(engine)
    app.state.passwords = PasswordService()
    app.state.limits = RateLimits(
        login_per_ip=settings.rate_limit_login_per_ip,
        login_global=settings.rate_limit_login_global,
        password_change=settings.rate_limit_password_change,
        tickets_short=settings.rate_limit_tickets_short,
        tickets_daily=settings.rate_limit_tickets_daily,
    )
    http.install(
        app, hsts=settings.secure_cookies, demo=settings.demo_mode,
        web=settings.web_dist_dir is not None,
    )

    @app.get("/api/v1/health")
    def health() -> dict[str, str]:
        """Show that the API process is running. No sign-in, no database access."""
        return {"status": "ok"}

    if settings.client_ip_diagnostics:  # temporary, for measuring the hosting proxy
        app.add_api_route(
            "/api/v1/diagnostics/address", address_report, methods=["GET"], include_in_schema=False
        )

    app.include_router(auth_router)
    app.include_router(users_router)
    app.include_router(tickets_router)
    app.include_router(dashboard_router)
    if settings.web_dist_dir is not None:
        web.mount(app, settings.web_dist_dir)  # last: it answers every other path
    return app
