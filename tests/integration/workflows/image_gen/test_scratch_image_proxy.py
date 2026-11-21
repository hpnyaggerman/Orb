"""The cloud image connection's proxy: what is stored, where it is used, and what presets carry."""

import json
import sqlite3

import httpx
import pytest

from backend.workflows.image_gen.config import normalize_config, resolve_style
from backend.workflows.image_gen.engine import openai_image_client
from backend.workflows.image_gen.engine.adapters.openai_image import OpenAICompatibleImageAdapter
from backend.workflows.image_gen.engine.openai_image_client import OpenAIImageClient

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels" * 32
PROXY = "socks5h://127.0.0.1:1080"


def _config(proxy: str = "") -> dict:
    return normalize_config(
        {
            "source": "cloud",
            "styles": [{"id": "anime", "label": "Anime", "connection": "xai", "model": "m"}],
            "default_style": "anime",
            "cloud": {"provider": "xai", "providers": {"xai": {"api_key": "sk-test", "proxy": proxy}}},
        }
    )


@pytest.mark.parametrize(
    "url, expected",
    [
        ("socks5://127.0.0.1:1080", "socks5://127.0.0.1:1080"),
        (PROXY, PROXY),
        ("http://proxy.example.test:8080", "http://proxy.example.test:8080"),
        ("https://user:secret@proxy.example.test:8443", "https://user:secret@proxy.example.test:8443"),
        ("   ", ""),
        ("ftp://proxy.example.test", ""),
        ("sock5://127.0.0.1:1080", ""),
        ("socks5://", ""),
        ("not a url", ""),
    ],
)
def test_the_normalizer_keeps_a_proxy_httpx_can_use_and_stores_anything_else_as_none(url, expected):
    assert _config(url)["cloud"]["providers"]["xai"]["proxy"] == expected


@pytest.mark.parametrize("url", ["http://p.test:1", "https://p.test:1", "socks5://p.test:1", PROXY])
def test_httpx_builds_a_client_for_each_kept_scheme(url):
    OpenAIImageClient("https://api.example.test/v1", "k", proxy=url)._http(5.0)


def test_a_blank_proxy_means_a_direct_connection():
    assert OpenAIImageClient("https://api.example.test/v1", "k", proxy="").proxy is None
    assert OpenAIImageClient("https://api.example.test/v1", "k").proxy is None
    assert OpenAIImageClient("https://api.example.test/v1", "k", proxy=PROXY).proxy == PROXY


async def test_the_proxy_rides_the_api_call_and_the_download_of_a_hosted_result(monkeypatch):
    seen: list[str | None] = []
    real = httpx.AsyncClient

    class Recording(real):
        def __init__(self, *args, **kwargs):
            # A real proxy mount would take the request before the mock transport sees it, so the proxy is recorded and dropped.
            seen.append(kwargs.pop("proxy", None))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(openai_image_client.httpx, "AsyncClient", Recording)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/images/generations"):
            return httpx.Response(200, json={"data": [{"url": "https://cdn.example.test/out.png"}]})
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    client = OpenAIImageClient("https://api.example.test/v1", "k", transport=httpx.MockTransport(handler), proxy=PROXY)
    image = await client.create_image("/images/generations", {"model": "m"}, provider_id="xai", timeout=10)
    assert image.data
    assert seen == [PROXY, PROXY]


def test_the_adapter_hands_the_connections_proxy_to_its_client():
    def bound(config):
        return OpenAICompatibleImageAdapter(config, resolve_style(config, "anime"))

    assert bound(_config(PROXY))._client(30.0).proxy == PROXY
    assert bound(_config())._client(30.0).proxy is None


async def test_the_endpoint_proxy_accepts_the_same_four_schemes(client):
    endpoint_id = (await client.get_json("/api/settings"))["active_endpoint_id"]
    for url in ("http://p.test:1", "https://p.test:1", "socks5://p.test:1", PROXY):
        saved = await client.put_json(f"/api/endpoints/{endpoint_id}", json={"proxy": url})
        assert saved["proxy"] == url
    refused = await client.put(f"/api/endpoints/{endpoint_id}", json={"proxy": "ftp://host"})
    assert refused.status_code == 422
    assert "http://, https://, socks5://, or socks5h://" in refused.text
    assert (await client.get_json(f"/api/endpoints/{endpoint_id}"))["proxy"] == PROXY


async def test_an_unusable_proxy_sent_to_the_server_is_saved_as_no_proxy(client):
    saved = await client.put_json("/api/workflows/image_gen/config", json={"config": _config() | {"cloud": {
        "provider": "xai", "providers": {"xai": {"api_key": "k", "proxy": "ftp://host"}}}}})
    assert saved["config"]["cloud"]["providers"]["xai"] == {"api_key": "k", "base_url": "", "proxy": ""}


async def test_presets_carry_the_connection_proxy_only_together_with_settings(client, db_path):
    await client.put_json("/api/workflows/image_gen/config", json={"config": _config(PROXY)})

    async def exported(**body) -> dict:
        name = (await client.post_json("/api/presets/export", json=body))["name"]
        with sqlite3.connect(str(db_path.parent / "snapshots" / name)) as conn:
            stored = json.loads(conn.execute("SELECT workflow_config FROM settings").fetchone()[0])
        return stored["image_gen"]["cloud"]["providers"]["xai"]

    without_settings = await exported(domains=["characters"])
    assert (without_settings["api_key"], without_settings["proxy"]) == ("", "")
    without_keys = await exported(domains=["configs"], strip_keys=True)
    assert (without_keys["api_key"], without_keys["proxy"]) == ("", PROXY)
    with_keys = await exported(domains=["configs"], strip_keys=False)
    assert (with_keys["api_key"], with_keys["proxy"]) == ("sk-test", PROXY)
