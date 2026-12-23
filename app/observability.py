"""Request logging, security audit log and safe JSON errors.

Everything goes to stdout as one line per event. Values are JSON-encoded, so
user input cannot forge extra log lines. Never log passwords, tokens, emails,
API keys or query strings.
"""
import json
import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

_root = logging.getLogger("app")
_requests = logging.getLogger("app.requests")
_audit = logging.getLogger("app.audit")


def configure_logging() -> None:
    _root.setLevel(logging.INFO)
    if not _root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        _root.addHandler(handler)


def audit(event: str, **fields) -> None:
    """Record a security-relevant action, e.g. audit("role_changed", actor_id=1)."""
    _audit.info(json.dumps({"event": event, **fields}))


def install_request_middleware(app: FastAPI, max_body_bytes: int) -> None:
    """Add before CORSMiddleware, so error responses still get CORS headers."""

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = uuid.uuid4().hex[:12]
        started = time.perf_counter()
        length = request.headers.get("content-length", "")
        if length.isdecimal() and int(length) > max_body_bytes:
            # Refuse before reading, so huge uploads never reach the disk.
            response = JSONResponse({"detail": "Request body is too large"}, status_code=413)
        else:
            try:
                response = await call_next(request)
            except Exception:
                # Full traceback in the server log, nothing internal to the client.
                _requests.exception("unhandled error request_id=%s", request_id)
                response = JSONResponse(
                    {"detail": "Internal server error", "request_id": request_id},
                    status_code=500)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        _requests.info(json.dumps({
            "request_id": request_id, "method": request.method, "path": request.url.path,
            "status": response.status_code,
            "ms": round((time.perf_counter() - started) * 1000),
        }))
        return response
