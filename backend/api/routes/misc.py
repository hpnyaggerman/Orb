"""Miscellaneous routes: frontend shell, themes."""

from __future__ import annotations

import json
import logging
import os

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse

from ...core import scrub_log
from ..deps import FRONTEND_DIR

logger = logging.getLogger(__name__)

router = APIRouter()

# What the page may load: this server, and what the page carries inline. A picture, a clip or a font from another site
# reaches it as this server's copy, so an address outside this list is one that slipped through. Sent as report-only: the
# browser loads everything as before and reports what the policy would refuse, which the route below logs.
_PAGE_POLICY = (
    "default-src 'self'; img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; "
    "report-uri /api/csp-report"
)
_PAGE_HEADERS = {
    "Content-Security-Policy-Report-Only": _PAGE_POLICY,
    # A link in a message is an address somebody else wrote: its name is not resolved before the user follows it.
    "X-DNS-Prefetch-Control": "off",
}
_MAX_REPORT_BYTES = 16384
# Each address is logged once per process, so a page that repaints cannot flood the log.
_reported: set[str] = set()


@router.get("/api/themes")
async def api_get_themes():
    themes_dir = os.path.join(FRONTEND_DIR, "themes")
    names = sorted(f[:-4] for f in os.listdir(themes_dir) if f.endswith(".css"))
    return {"themes": names}


@router.get("/")
async def serve_frontend():
    return FileResponse(os.path.join(FRONTEND_DIR, "index.html"), headers=_PAGE_HEADERS)


@router.post("/api/csp-report")
async def api_csp_report(request: Request) -> Response:
    """Log an address the page loaded that its content policy would refuse."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) <= _MAX_REPORT_BYTES:
        try:
            report = json.loads(await request.body()).get("csp-report") or {}
        except (ValueError, AttributeError):
            report = {}
        blocked = str(report.get("blocked-uri") or "")[:200]
        directive = str(report.get("effective-directive") or report.get("violated-directive") or "")[:60]
        key = f"{directive} {blocked}"
        if blocked and key not in _reported and len(_reported) < 256:
            _reported.add(key)
            logger.warning(
                "The page loaded %s, which its content policy would refuse (%s)", scrub_log(blocked), scrub_log(directive)
            )
    return Response(status_code=204)
