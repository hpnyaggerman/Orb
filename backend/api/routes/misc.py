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
# reaches it as this server's copy, so an address outside this list is one that slipped through, and the browser refuses it.
_LOADS = (
    "img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self' data: blob:; frame-src 'self'; object-src 'none'"
)
_REPORT_TO = "report-uri /api/csp-report"
# Scripts are in the whole policy only, which is sent as report-only: the page still carries inline handlers, and a rule
# for scripts, or a default that reaches them, would stop those. What the whole policy would refuse beyond the loads is
# reported and logged, not stopped.
_WHOLE_POLICY = f"default-src 'self'; {_LOADS}; worker-src 'self' blob:; base-uri 'self'; form-action 'self'; {_REPORT_TO}"
_PAGE_HEADERS = {
    "Content-Security-Policy": f"{_LOADS}; {_REPORT_TO}",
    "Content-Security-Policy-Report-Only": _WHOLE_POLICY,
    # A link in a message is an address somebody else wrote: its name is not resolved before the user follows it.
    "X-DNS-Prefetch-Control": "off",
}
_REFUSED_KINDS = frozenset(directive.split()[0] for directive in _LOADS.split("; "))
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


def _was_refused(report: dict) -> bool:
    """Whether the browser stopped the load, as against only reporting it."""
    said = report.get("disposition")
    if said in ("enforce", "report"):
        return said == "enforce"
    # A browser that does not say: the policy that only reports is the one with a default.
    return "default-src" not in str(report.get("original-policy") or "")


@router.post("/api/csp-report")
async def api_csp_report(request: Request) -> Response:
    """Log an address the page was kept from loading, or one its whole policy would refuse."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) <= _MAX_REPORT_BYTES:
        try:
            report = json.loads(await request.body()).get("csp-report") or {}
        except (ValueError, AttributeError):
            report = {}
        blocked = str(report.get("blocked-uri") or "")[:200]
        directive = str(report.get("effective-directive") or report.get("violated-directive") or "")[:60]
        refused = _was_refused(report)
        # A load the page was kept from breaks both policies; the one that stopped it is the one to log.
        twice = not refused and directive.removesuffix("-elem").removesuffix("-attr") in _REFUSED_KINDS
        key = f"{directive} {blocked}"
        if blocked and not twice and key not in _reported and len(_reported) < 256:
            _reported.add(key)
            words = (
                "The page was kept from loading %s by its content policy (%s)"
                if refused
                else "The page loaded %s, which its content policy would refuse (%s)"
            )
            logger.warning(words, scrub_log(blocked), scrub_log(directive))
    return Response(status_code=204)
