"""BioTrace backend (Member 2) — FastAPI application entry point.

Run:  uvicorn app.main:app --reload   (needs .env with JWT_SECRET — see README)
Docs: http://127.0.0.1:8000/docs
"""
import os

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .config import Settings, get_settings, require_jwt_secret
from .database import make_engine, make_session_factory
from .observability import configure_logging, install_request_middleware
from .routers import auth, catalog, observations
from .seed import init_db
from .services.rate_limit import RateLimiter


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    # Refuse to start with a missing/public/short secret, however settings
    # were constructed — a known secret means forgeable admin tokens.
    settings.jwt_secret = require_jwt_secret(settings.jwt_secret)
    configure_logging()
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    init_db(engine, session_factory, seed_demo=settings.seed_demo_data)
    os.makedirs(settings.upload_dir, exist_ok=True)

    app = FastAPI(
        title="BioTrace API",
        description="Campus tree identification & monitoring backend (Member 2). "
                    "Frontend: Karan. AI API: Member 3. Database/GIS: Member 4. "
                    "Verification/testing: Member 5.",
        version="0.3.0",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.login_limiter = RateLimiter(
        settings.login_rate_limit, settings.login_rate_window_seconds,
        "Too many failed login attempts. Try again in a few minutes.",
    )
    app.state.ai_limiter = RateLimiter(
        settings.ai_rate_limit, settings.ai_rate_window_seconds,
        "Upload limit reached. Try again later.",
    )

    # Order matters: middleware added last runs outermost, and CORS must wrap
    # the error handling or browsers report every 500 as a CORS failure.
    install_request_middleware(app, settings.max_body_bytes)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Browsers hide other response headers from JavaScript.
        expose_headers=["X-Total-Count", "X-Request-ID", "Retry-After"],
    )

    @app.get("/health", tags=["health"])
    def health(response: Response):
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            database = "ok"
        except Exception:
            database = "unavailable"
            response.status_code = 503
        return {"status": "ok" if database == "ok" else "degraded",
                "service": "biotrace-backend", "database": database,
                "ai_mode": "live" if settings.ai_api_url else "mock"}

    @app.get("/api/v1/health", tags=["health"])
    def health_v1(response: Response):
        return health(response)

    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(catalog.router, prefix="/api/v1")
    app.include_router(observations.router, prefix="/api/v1")
    app.mount("/uploads", StaticFiles(directory=settings.upload_dir), name="uploads")
    return app


app = create_app()
