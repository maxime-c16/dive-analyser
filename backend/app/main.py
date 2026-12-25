"""FastAPI application entry point"""

import asyncio
import logging
import math
from contextlib import asynccontextmanager
from time import perf_counter
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.engine import make_url
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.database import init_db
from app.api.v1 import v1_router
from app.services.photos_autosave import RedactShortcutLinks, redact_link

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)
logging.getLogger("uvicorn.access").addFilter(RedactShortcutLinks())

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan management"""
    # Startup
    logger.info("Starting Diving Analytics API")
    init_db()
    db_url = make_url(settings.database_url)
    logger.info("Connected to database: %s", db_url.render_as_string(hide_password=True))

    from app.services.upload_queue import start_worker
    upload_worker_stop = start_worker()
    from app.services.session_videos import start_reconciler
    session_reconciler_stop = start_reconciler()
    from app.services.xray import loop_lag
    lag_task = asyncio.create_task(loop_lag.run())
    # The first playback grant after a deploy used to pay the 2-6 s boto3
    # import + client build; do it now, off the event loop.
    import threading
    from app.services import b2_presign
    threading.Thread(target=b2_presign.prewarm_client, name="b2-client-prewarm", daemon=True).start()
    from app.database import SessionLocal
    from app.services.playback_probe import start_probe
    probe_stop = start_probe(SessionLocal)
    try:
        yield
    finally:
        upload_worker_stop.set()
        if probe_stop is not None:
            probe_stop.set()
        if session_reconciler_stop is not None:
            session_reconciler_stop.set()
        lag_task.cancel()
        try:
            await lag_task
        except asyncio.CancelledError:
            pass

    # Shutdown
    logger.info("Shutting down Diving Analytics API")


# Create FastAPI app
app = FastAPI(
    title=settings.api_title,
    version=settings.api_version,
    description="Interactive analytics API for diving performance tracking",
    lifespan=lifespan,
)


def _sanitize_non_finite(obj):
    if isinstance(obj, float):
        return str(obj) if not math.isfinite(obj) else obj
    if isinstance(obj, dict):
        return {k: _sanitize_non_finite(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_non_finite(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_sanitize_non_finite(v) for v in obj)
    return obj


@app.exception_handler(RequestValidationError)
async def _request_validation_handler(_request: Request, exc: RequestValidationError):
    """Ensure validation errors containing non-finite floats (e.g. 1e400) serialize as 422, never 500."""
    return JSONResponse(
        status_code=422,
        content={"detail": _sanitize_non_finite(jsonable_encoder(exc.errors()))},
    )

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class _SlowRequestLogger:
    """Pure ASGI slow-request logger.

    Replaces the former @app.middleware("http") / BaseHTTPMiddleware approach
    that caused SQLAlchemy sessions to leak when clients disconnected (HTTP
    499).  BaseHTTPMiddleware defers dependency-generator teardown (db.close)
    until the response body is consumed by the middleware coroutine; a client
    disconnect means that never happens, leaving connections "idle in
    transaction" with row-level locks until Postgres kills them.

    This middleware awaits the inner ASGI app directly so teardown runs as
    part of the normal request lifecycle and is unaffected by client drops.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started_at = perf_counter()
        from app.services.xray import request_timing
        timing = {"auth": 0.0, "db": 0.0}
        token = request_timing.set(timing)
        status_code = 0

        async def send_with_capture(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message.get("status", 0)
                if scope.get("path", "").startswith("/api/"):
                    # auth and db overlap; app is total time until response headers.
                    total = (perf_counter() - started_at) * 1000
                    value = f'auth;dur={timing["auth"]:.2f}, db;dur={timing["db"]:.2f}, app;dur={total:.2f}'
                    message.setdefault("headers", []).append((b"server-timing", value.encode("ascii")))
            await send(message)

        try:
            await self.app(scope, receive, send_with_capture)
        finally:
            request_timing.reset(token)
        elapsed_ms = (perf_counter() - started_at) * 1000
        if elapsed_ms >= settings.slow_request_log_ms:
            logger.warning(
                "Slow request: %s %s -> %s in %.1fms",
                scope.get("method", "?"),
                redact_link(scope.get("path", "?")),
                status_code,
                elapsed_ms,
            )


app.add_middleware(_SlowRequestLogger)


# Health check endpoint
@app.get("/health", tags=["health"])
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "api": settings.api_title,
        "version": settings.api_version,
    }


# Root endpoint
@app.get("/", tags=["root"])
async def root():
    """Root endpoint"""
    return {
        "message": "Diving Analytics API",
        "docs": "/docs",
        "openapi": "/openapi.json",
    }


# Include API routes
app.include_router(v1_router)

logger.info("FastAPI application initialized")
