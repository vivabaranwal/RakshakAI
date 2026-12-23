"""Request size limits, response headers and per-IP rate limiting."""
import logging
import threading
import time
from collections import defaultdict, deque

from fastapi import Request
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from .config import MAX_UPLOAD_BYTES, TRUST_PROXY_HEADERS
from .errors import ApiError, ErrorCode, error_body

logger = logging.getLogger(__name__)

UPLOAD_PATH = "/api/v1/analyze"
# Multipart boundaries and the mode field sit on top of the file itself.
MAX_UPLOAD_BODY = MAX_UPLOAD_BYTES + 64 * 1024
MAX_JSON_BODY = 64 * 1024

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Cache-Control": "no-store",
}
API_CSP = "default-src 'none'; frame-ancestors 'none'"
DOCS_PATHS = ("/docs", "/redoc")


def _too_large(limit: int) -> ApiError:
    return ApiError(
        413, ErrorCode.FILE_TOO_LARGE,
        f"File too large. Maximum size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
        if limit == MAX_UPLOAD_BODY else "The request is too large.",
    )


class GuardMiddleware:
    """
    Caps the request body before anything parses it, adds security headers, and
    turns unhandled exceptions into the standard error body.

    Runs inside CORSMiddleware so the frontend can read these errors too.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope["path"]
        limit = MAX_UPLOAD_BODY if path == UPLOAD_PATH else MAX_JSON_BODY
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _too_large(limit)
            return message

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if path not in DOCS_PATHS:
                    headers.setdefault("Content-Security-Policy", API_CSP)
            await send(message)

        async def respond(status, code, text):
            await JSONResponse(error_body(code, text, status), status_code=status)(
                scope, receive, send_with_headers
            )

        length = dict(scope["headers"]).get(b"content-length", b"0")
        if not length.isdigit():
            await respond(400, ErrorCode.VALIDATION_ERROR, "Invalid Content-Length header.")
            return
        if int(length) > limit:
            error = _too_large(limit)
            await respond(413, error.code, error.detail)
            return

        try:
            await self.app(scope, limited_receive, send_with_headers)
        except Exception:
            logger.exception("Unhandled error on %s %s", scope["method"], path)
            if started:
                raise
            await respond(
                500, ErrorCode.INTERNAL_ERROR,
                "An unexpected server error occurred. Please try again.",
            )


def client_ip(request: Request) -> str:
    if TRUST_PROXY_HEADERS:
        # Set by Cloudflare in front of Render, which overwrites any value the
        # client sent. X-Forwarded-For can be forged, so it is only a fallback.
        ip = request.headers.get("cf-connecting-ip")
        if not ip:
            ip = request.headers.get("x-forwarded-for", "").split(",")[0]
        if ip.strip():
            return ip.strip()[:64]
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """Sliding-window limit per IP, in memory. Enough for a single instance."""

    MAX_KEYS = 10_000

    def __init__(self, limit: int, window_seconds: int, message: str):
        self.limit = limit
        self.window = window_seconds
        self.message = message
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def reset(self):
        with self._lock:
            self._hits.clear()

    def _prune(self, now: float):
        for key in [k for k, hits in self._hits.items() if hits[-1] <= now - self.window]:
            del self._hits[key]

    def __call__(self, request: Request):
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > self.MAX_KEYS:
                self._prune(now)
            hits = self._hits[client_ip(request)]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry_after = int(hits[0] + self.window - now) + 1
                raise ApiError(
                    429, ErrorCode.RATE_LIMITED, self.message,
                    headers={"Retry-After": str(retry_after)},
                )
            hits.append(now)
