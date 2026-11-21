"""Outside media for the browser: fetched by this server, never by the browser itself."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ...features import remote_media

router = APIRouter()

# The bytes come from a site nobody here vouches for, so a direct visit must not run them as a page on this server's origin.
# The browser may keep the copy for a day; after that the copy on disk answers.
_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cache-Control": "private, max-age=86400",
}


@router.get("/api/remote-media")
async def api_remote_media(url: str, request: Request):
    """A picture, a clip or a font from another site, as this server fetched it through the proxy in force and keeps it."""
    # A fetch costs a connection and disk space, so only this application's own pages may order one: another site's page
    # could otherwise order it through a visitor's browser.
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(status_code=403, detail="Refused a fetch requested by another site.")
    try:
        media = await remote_media.fetch(url)
    except remote_media.RemoteMediaError as failure:
        raise HTTPException(status_code=failure.status, detail=failure.detail) from None
    return FileResponse(media.path, media_type=media.media_type, headers=_HEADERS)
