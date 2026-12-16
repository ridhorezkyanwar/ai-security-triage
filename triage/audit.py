"""Minimal request audit logging without collecting user-submitted or secret data."""

from __future__ import annotations

import json
import logging
import time
import uuid

from fastapi import Request
from starlette.responses import Response

logger = logging.getLogger("triage.audit")


async def audit_http_request(request: Request, call_next) -> Response:
    """Log request metadata only; never log bodies, headers, query strings, or client IPs."""
    request_id = uuid.uuid4().hex
    started_at = time.perf_counter()
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        event = {
            "event": "http_request",
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": status_code,
            "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
        }
        logger.info(json.dumps(event, separators=(",", ":"), sort_keys=True))
