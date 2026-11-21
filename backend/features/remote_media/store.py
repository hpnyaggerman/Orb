"""Fetch outside media for the browser and keep one copy of each address on disk.

A page that shows a picture, a clip or a font from another site asks this server for it instead. The server fetches it once,
through the proxy in force, and keeps the copy beside the database, so the browser never contacts the other site and a later
showing opens no connection at all.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from ...core import scrub_log
from ...core.outbound import AddressRefused, outbound_proxy, require_public
from ...database import current_db_path

logger = logging.getLogger(__name__)

#: The largest file fetched. A longer one is refused, not cut.
MAX_BYTES = 50 * 1024 * 1024
#: What the copies may take on disk together. The least recently shown go first.
BUDGET_BYTES = 500 * 1024 * 1024
#: How long a copy is shown without asking its site again.
FRESH_SECONDS = 7 * 24 * 3600
#: How long an address that failed is left alone, so that a repainting page does not keep trying a dead site.
RETRY_SECONDS = 300

_URL_CHARS = 2000
_TIMEOUT_S = 30.0
_MAX_REDIRECTS = 5
_FAILED_LIMIT = 256
_ABANDONED_PART_SECONDS = 3600
# Sites that answer a script's default agent with 403 answer a browser's.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept": "image/*,video/*,audio/*,font/*,*/*;q=0.5",
}
_MEDIA_PREFIXES = ("image/", "audio/", "video/", "font/")
# Fonts, clips and plain files as servers label them. None of these runs in a page.
_MEDIA_TYPES = frozenset(
    {
        "application/font-woff",
        "application/font-woff2",
        "application/font-sfnt",
        "application/vnd.ms-fontobject",
        "application/x-font-ttf",
        "application/x-font-otf",
        "application/x-font-woff",
        "application/ogg",
        "application/octet-stream",
        "binary/octet-stream",
    }
)
_REFUSALS = {
    "scheme": "Only http and https addresses are fetched.",
    "unresolved": "No site was found at {host}.",
    "private": "{host} is a private address, which is not fetched.",
}


class RemoteMediaError(Exception):
    """Why an outside address is not served; ``status`` is the HTTP status the route answers with."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class RemoteMedia:
    """One copy on disk and the type its site gave it."""

    path: str
    media_type: str


# One fetch per address at a time: a second request for it waits for the first.
_fetching: dict[str, asyncio.Task[RemoteMedia]] = {}
# Addresses that failed lately, by key: when one may be tried again, and how it failed.
_failed: dict[str, tuple[float, RemoteMediaError]] = {}


def cache_dir() -> str:
    """Where the copies live: beside the database, so that each data directory has its own."""
    return os.path.join(os.path.dirname(os.path.abspath(current_db_path())), "remote_media")


def _paths(key: str) -> tuple[str, str]:
    body = os.path.join(cache_dir(), key[:2], key)
    return body, f"{body}.json"


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or "that address"
    except ValueError:
        return "that address"


def _held(key: str) -> tuple[RemoteMedia, float] | None:
    """The copy for *key* and when it was fetched; reading it marks it as shown now."""
    body, facts_path = _paths(key)
    try:
        with open(facts_path, encoding="utf-8") as handle:
            facts = json.load(handle)
        media = RemoteMedia(body, str(facts["type"]))
        fetched = float(facts["fetched"])
        os.utime(body)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return media, fetched


async def fetch(url: str) -> RemoteMedia:
    """The copy of *url* on disk, fetched first when there is none or it has aged.

    When an aged copy cannot be fetched again, it is the answer all the same.
    """
    if len(url) > _URL_CHARS:
        raise RemoteMediaError(414, "That address is too long.")
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    held = await asyncio.to_thread(_held, key)
    if held and time.time() - held[1] < FRESH_SECONDS:
        return held[0]
    failed = _failed.get(key)
    if failed and failed[0] > time.monotonic():
        if held:
            return held[0]
        raise failed[1]
    task = _fetching.get(key)
    if task is None:
        task = asyncio.ensure_future(_refresh(url, key, held[0] if held else None))
        _fetching[key] = task
        task.add_done_callback(lambda done: _settle(key, done))
    # Shielded: a browser that gives up must not cancel the fetch other requests wait for.
    return await asyncio.shield(task)


def _settle(key: str, done: asyncio.Task[RemoteMedia]) -> None:
    _fetching.pop(key, None)
    if not done.cancelled():
        # Read here so that a failure nobody waited for is not reported as never retrieved.
        done.exception()


async def _refresh(url: str, key: str, stale: RemoteMedia | None) -> RemoteMedia:
    try:
        media = await _download(url, key)
    except RemoteMediaError as failure:
        if len(_failed) >= _FAILED_LIMIT:
            _failed.clear()
        _failed[key] = (time.monotonic() + RETRY_SECONDS, failure)
        logger.info("Outside media from %s was not fetched: %s", scrub_log(_host(url)), scrub_log(failure.detail))
        if stale is None:
            raise
        return stale
    _failed.pop(key, None)
    await asyncio.to_thread(_keep_within_budget, media.path)
    return media


async def _refuse_private(request: httpx.Request) -> None:
    await require_public(str(request.url))


def _client(target: str) -> httpx.AsyncClient:
    """The client for one fetch. Every hop, a redirect included, is checked before it is made."""
    return httpx.AsyncClient(
        timeout=_TIMEOUT_S,
        headers=_HEADERS,
        follow_redirects=True,
        max_redirects=_MAX_REDIRECTS,
        event_hooks={"request": [_refuse_private]},
        proxy=outbound_proxy(target),
    )


async def _download(url: str, key: str) -> RemoteMedia:
    host = _host(url)
    body, facts_path = _paths(key)
    # Written beside the copy and moved into place, so that a reader never sees half a file.
    partial = f"{body}.{os.getpid()}.part"
    limit = f"The file at {host} is larger than {MAX_BYTES // (1024 * 1024)} MB."
    try:
        os.makedirs(os.path.dirname(body), exist_ok=True)
        async with _client(url) as client, client.stream("GET", url) as response:
            if response.status_code != 200:
                raise RemoteMediaError(502, f"{host} answered HTTP {response.status_code}.")
            media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if not (media_type.startswith(_MEDIA_PREFIXES) or media_type in _MEDIA_TYPES):
                kind = media_type or "something without a type"
                raise RemoteMediaError(415, f"{host} sent {kind}, which is not a picture, a clip or a font.")
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_BYTES:
                raise RemoteMediaError(413, limit)
            size = 0
            with open(partial, "wb") as out:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise RemoteMediaError(413, limit)
                    out.write(chunk)
        with open(f"{facts_path}.part", "w", encoding="utf-8") as handle:
            json.dump({"type": media_type, "fetched": time.time(), "host": host}, handle)
        os.replace(partial, body)
        os.replace(f"{facts_path}.part", facts_path)
    except AddressRefused as refused:
        raise RemoteMediaError(403, _REFUSALS[refused.reason].format(host=refused.host or host)) from None
    except httpx.InvalidURL:
        raise RemoteMediaError(400, "That is not a web address.") from None
    except httpx.HTTPError as exc:
        raise RemoteMediaError(502, f"{host} could not be reached ({type(exc).__name__}).") from None
    finally:
        with contextlib.suppress(OSError):
            os.remove(partial)
    logger.info("Fetched %s from %s for the browser: %d bytes", scrub_log(media_type), scrub_log(host), size)
    return RemoteMedia(body, media_type)


def _keep_within_budget(newest: str) -> None:
    """Remove the least recently shown copies until the rest fit the budget. *newest* stays."""
    copies: list[tuple[float, int, str]] = []
    total = 0
    now = time.time()
    try:
        folders = [entry.path for entry in os.scandir(cache_dir()) if entry.is_dir()]
    except OSError:
        return
    for folder in folders:
        with contextlib.suppress(OSError):
            for entry in os.scandir(folder):
                stat = entry.stat()
                if entry.name.endswith(".part"):
                    # Left by a process that died mid-fetch.
                    if now - stat.st_mtime > _ABANDONED_PART_SECONDS:
                        os.remove(entry.path)
                elif not entry.name.endswith(".json"):
                    copies.append((stat.st_mtime, stat.st_size, entry.path))
                    total += stat.st_size
    for _shown, size, path in sorted(copies):
        if total <= BUDGET_BYTES:
            break
        if path == newest:
            continue
        for doomed in (path, f"{path}.json"):
            with contextlib.suppress(OSError):
                os.remove(doomed)
        total -= size
