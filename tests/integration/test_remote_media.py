"""Outside media fetched for the browser: what is fetched, how it is kept, and what the page is told."""

import asyncio
import ipaddress
import logging
import os
import re
import sqlite3
import types
from importlib import import_module

import httpx
import pytest

from backend.core.outbound import AddressRefused, require_public, set_global_proxy
from backend.database.preset_schema import PRESERVED_COLUMNS
from backend.features.remote_media import store

PROXY = "socks5h://127.0.0.1:1080"
PICTURE = b"\x89PNG\r\n" + b"0" * 60
ADDRESSES = {"pics.example": "93.184.216.34", "inside.example": "10.0.0.5", "localhost": "127.0.0.1"}


def _picture(_request=None) -> httpx.Response:
    return httpx.Response(200, content=PICTURE, headers={"content-type": "image/png"})


@pytest.fixture
async def outside(monkeypatch, tmp_path):
    """The world beyond this server: one handler that answers every fetch, and a resolver that knows three names."""
    world = types.SimpleNamespace(requests=[], proxies=[], lookups=[], answer=_picture)
    real_client = httpx.AsyncClient

    async def handler(request):
        world.requests.append(str(request.url))
        answer = world.answer(request)
        return await answer if asyncio.iscoroutine(answer) else answer

    def client(*, proxy, **kwargs):
        world.proxies.append(proxy)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    async def lookup(host, port, **kwargs):
        world.lookups.append(host)
        if host not in ADDRESSES:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                raise OSError("no such name") from None
        return [(None, None, None, "", (ADDRESSES.get(host, host), 0))]

    monkeypatch.setattr(store.httpx, "AsyncClient", client)
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    monkeypatch.setattr(store, "cache_dir", lambda: str(tmp_path / "remote_media"))
    store._failed.clear()
    yield world
    set_global_proxy("")
    store._failed.clear()


async def test_a_picture_is_fetched_once_and_then_served_from_this_server(client, outside):
    asked = {"url": "https://pics.example/cat.png"}
    first = await client.get("/api/remote-media", params=asked)
    assert (first.status_code, first.content, first.headers["content-type"]) == (200, PICTURE, "image/png")
    assert first.headers["x-content-type-options"] == "nosniff"
    assert first.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert first.headers["cache-control"] == "private, max-age=86400"
    assert (await client.get("/api/remote-media", params=asked)).content == PICTURE
    part = await client.get("/api/remote-media", params=asked, headers={"Range": "bytes=0-3"})
    assert (part.status_code, part.content) == (206, PICTURE[:4]), "a clip can be sought in"
    assert outside.requests == ["https://pics.example/cat.png"], "a later showing opens no connection"


async def test_the_fetch_goes_through_the_proxy_in_force_and_looks_no_name_up_behind_it(outside):
    await store.fetch("https://pics.example/a.png")
    assert (outside.proxies, outside.lookups) == ([None], ["pics.example"])
    set_global_proxy(PROXY)
    await store.fetch("https://pics.example/b.png")
    assert (outside.proxies, outside.lookups) == ([None, PROXY], ["pics.example"])


@pytest.mark.parametrize("proxy", ["", PROXY])
@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:8899/api/settings", "http://192.168.1.1/admin", "http://localhost/x", "ftp://pics.example/a.png"]
)
async def test_an_address_on_this_machine_or_its_network_is_never_fetched(outside, url, proxy):
    set_global_proxy(proxy)
    with pytest.raises(store.RemoteMediaError) as refused:
        await store.fetch(url)
    assert refused.value.status == 403
    assert outside.requests == []


async def test_a_name_that_leads_to_a_private_address_is_refused_on_the_first_hop_and_on_a_redirect(outside):
    with pytest.raises(store.RemoteMediaError) as refused:
        await store.fetch("http://inside.example/a.png")
    assert refused.value.status == 403
    outside.answer = lambda request: httpx.Response(302, headers={"location": "http://10.0.0.5/secret.png"})
    with pytest.raises(store.RemoteMediaError) as moved:
        await store.fetch("https://pics.example/moved.png")
    assert moved.value.status == 403
    assert outside.requests == ["https://pics.example/moved.png"]


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("text/html; charset=utf-8", 415),
        ("application/json", 415),
        ("", 415),
        ("font/woff2", None),
        ("application/octet-stream", None),
        ("video/mp4", None),
        ("IMAGE/SVG+XML", None),
    ],
)
async def test_only_pictures_clips_and_fonts_are_fetched(outside, kind, status):
    outside.answer = lambda request: httpx.Response(200, content=b"bytes", headers={"content-type": kind} if kind else {})
    if status is None:
        assert (await store.fetch("https://pics.example/file")).media_type == kind.lower()
        return
    with pytest.raises(store.RemoteMediaError) as refused:
        await store.fetch("https://pics.example/file")
    assert refused.value.status == status


@pytest.mark.parametrize("declared", [True, False])
async def test_a_file_over_the_limit_is_refused_and_leaves_nothing(outside, monkeypatch, tmp_path, declared):
    async def pieces():
        yield b"x" * 10
        yield b"y" * 10

    body = b"x" * 20 if declared else pieces()
    outside.answer = lambda request: httpx.Response(200, content=body, headers={"content-type": "image/png"})
    monkeypatch.setattr(store, "MAX_BYTES", 16)
    with pytest.raises(store.RemoteMediaError) as refused:
        await store.fetch("https://pics.example/huge.png")
    assert refused.value.status == 413
    assert not [name for _root, _dirs, names in os.walk(tmp_path / "remote_media") for name in names]


async def test_an_aged_copy_is_fetched_again_and_kept_when_its_site_fails(outside, monkeypatch):
    url = "https://pics.example/avatar.png"
    first = await store.fetch(url)
    monkeypatch.setattr(store, "FRESH_SECONDS", 0)
    await store.fetch(url)
    assert len(outside.requests) == 2
    outside.answer = lambda request: httpx.Response(500)
    kept = await store.fetch(url)
    assert kept == first
    with open(kept.path, "rb") as handle:
        assert handle.read() == PICTURE
    await store.fetch(url)
    assert len(outside.requests) == 3, "a site that just failed is left alone for a while"


async def test_a_failed_address_is_not_tried_again_at_once(outside):
    outside.answer = lambda request: httpx.Response(404)
    for _ in range(2):
        with pytest.raises(store.RemoteMediaError) as failed:
            await store.fetch("https://pics.example/gone.png")
        assert failed.value.status == 502
    assert len(outside.requests) == 1


async def test_two_requests_for_one_address_share_one_fetch(outside):
    gate = asyncio.Event()

    async def slow(request):
        await gate.wait()
        return _picture()

    outside.answer = slow
    both = [asyncio.ensure_future(store.fetch("https://pics.example/same.png")) for _ in range(2)]
    await asyncio.sleep(0.05)
    gate.set()
    first, second = await asyncio.gather(*both)
    assert first == second
    assert len(outside.requests) == 1


async def test_the_least_recently_shown_copies_go_when_the_budget_is_full(outside, monkeypatch):
    monkeypatch.setattr(store, "BUDGET_BYTES", 2 * len(PICTURE) + 10)
    oldest = await store.fetch("https://pics.example/1.png")
    kept = await store.fetch("https://pics.example/2.png")
    os.utime(oldest.path, (1, 1))
    newest = await store.fetch("https://pics.example/3.png")
    assert not os.path.exists(oldest.path)
    assert not os.path.exists(f"{oldest.path}.json")
    assert os.path.exists(kept.path)
    assert os.path.exists(newest.path)


async def test_another_sites_page_cannot_order_a_fetch(client, outside):
    asked = {"url": "https://pics.example/x.png"}
    refused = await client.get("/api/remote-media", params=asked, headers={"Sec-Fetch-Site": "cross-site"})
    assert refused.status_code == 403
    assert outside.requests == []
    assert (await client.get("/api/remote-media", params=asked, headers={"Sec-Fetch-Site": "same-origin"})).status_code == 200


async def test_the_route_says_why_an_address_is_not_served(client, outside):
    refused = await client.get("/api/remote-media", params={"url": "http://192.168.1.1/admin"})
    assert refused.status_code == 403
    assert "private address" in refused.json()["detail"]
    assert (await client.get("/api/remote-media")).status_code == 422


async def test_the_page_refuses_outside_loads_and_reports_what_its_whole_policy_would(client, caplog):
    from backend.api.routes import misc

    misc._reported.clear()
    page = await client.get("/")
    refused = {part.split()[0]: part.split()[1:] for part in page.headers["content-security-policy"].split("; ")}
    # What the page loads comes from this server or is carried inline, kind by kind.
    assert refused["img-src"] == ["'self'", "data:", "blob:"]
    assert refused["media-src"] == ["'self'", "data:", "blob:"]
    assert refused["font-src"] == ["'self'", "data:"]
    assert refused["style-src"] == ["'self'", "'unsafe-inline'"]
    assert refused["connect-src"] == ["'self'", "data:", "blob:"]
    assert refused["frame-src"] == ["'self'"]
    assert refused["object-src"] == ["'none'"]
    assert refused["report-uri"] == ["/api/csp-report"]
    # Scripts are left alone: the page still carries inline handlers, which a rule for scripts, or a default, would stop.
    assert not {"default-src", "script-src", "script-src-elem", "script-src-attr", "worker-src"} & set(refused)
    whole = page.headers["content-security-policy-report-only"]
    assert "default-src 'self'" in whole and "report-uri /api/csp-report" in whole
    assert all(f"{kind} {' '.join(sources)}" in whole for kind, sources in refused.items()), (
        "the whole policy has the loads too"
    )
    assert page.headers["x-dns-prefetch-control"] == "off"

    async def reported(kind: str, address: str, **said) -> None:
        body = {"csp-report": {"blocked-uri": address, "effective-directive": kind, **said}}
        assert (await client.post("/api/csp-report", json=body)).status_code == 204

    picture = "https://pics.example/x.png"
    with caplog.at_level(logging.WARNING, logger="backend.api.routes.misc"):
        for _ in range(2):
            # A load the page was kept from is reported by both policies; the one that stopped it is the one logged.
            await reported("img-src", picture, disposition="report")
            await reported("img-src", picture, disposition="enforce")
        await reported("style-src-elem", "https://css.example/a.css", disposition="enforce")
        await reported("script-src-attr", "inline", disposition="report")
        # A browser that does not say which policy it was: the one that only reports is the one with a default.
        await reported("font-src", "https://old.example/f.woff2", **{"original-policy": "img-src 'self'; font-src 'self'"})
        await reported("font-src", "https://old.example/g.woff2", **{"original-policy": "default-src 'self'; font-src 'self'"})
        assert (await client.post("/api/csp-report", content=b"not json")).status_code == 204
    logged = [record.getMessage() for record in caplog.records if "content policy" in record.getMessage()]
    assert len(logged) == 4, "one line per address, however often the page repaints"
    assert picture in logged[0] and "img-src" in logged[0] and "kept from loading" in logged[0]
    assert "https://css.example/a.css" in logged[1] and "kept from loading" in logged[1]
    assert "inline" in logged[2] and "would refuse" in logged[2]
    assert "https://old.example/f.woff2" in logged[3] and "kept from loading" in logged[3]


async def test_outside_content_in_messages_is_a_switch_that_is_off_until_set(client):
    assert not (await client.get("/api/settings")).json()["message_remote_content"]
    assert (await client.put("/api/settings", json={"message_remote_content": True})).status_code == 200
    assert (await client.get("/api/settings")).json()["message_remote_content"]
    assert "message_remote_content" in PRESERVED_COLUMNS["settings"], "a preset from elsewhere does not switch it"


def test_the_migration_adds_the_switch_once(tmp_path):
    migration = import_module("backend.database.migrations.8008_message_remote_content")
    conn = sqlite3.connect(tmp_path / "before.db")
    conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, global_proxy_url TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT INTO settings (id) VALUES (1)")
    migration.migrate(conn)
    migration.migrate(conn)
    assert conn.execute("SELECT message_remote_content FROM settings").fetchone() == (0,)
    conn.close()


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://pics.example/x", "scheme"),
        ("https:///x", "scheme"),
        ("http://nowhere.example/x", "unresolved"),
        ("http://inside.example/x", "private"),
        ("http://[::1]/x", "private"),
    ],
)
async def test_the_address_rule_says_why_it_refuses(outside, url, reason):
    with pytest.raises(AddressRefused) as refused:
        await require_public(url)
    assert refused.value.reason == reason
    await require_public("https://pics.example/x")


async def test_the_page_reader_words_its_refusals_as_before(outside):
    from backend.features.assistant.contracts import ToolFailure
    from backend.features.assistant.tools import web

    for url, said in [
        ("ftp://pics.example/x", "Only http and https addresses can be read."),
        ("http://nowhere.example/x", "No site was found at nowhere.example."),
        ("http://inside.example/x", "inside.example is a private address, which this tool does not read."),
    ]:
        with pytest.raises(ToolFailure, match=re.escape(said)):
            await web._refuse_private(httpx.Request("GET", url))
