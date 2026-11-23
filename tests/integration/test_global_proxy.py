"""The global proxy: which connections it reaches, which keep their own, and the settings that switch it."""

import ast
import sqlite3
import subprocess
import sys
import types
from importlib import import_module
from pathlib import Path

import httpx
import pytest

from backend.core.outbound import outbound_proxy, public_proxy, set_global_proxy

GLOBAL = "socks5h://127.0.0.1:1080"
OWN = "http://own.example:3128"
BACKEND = Path(__file__).resolve().parents[2] / "backend"
# Clients that only ever reach a server this application started on the same machine.
LOOPBACK_ONLY = {"inference/local_models/llama_server/client.py", "inference/local_models/zonos_server/host.py"}


@pytest.fixture(autouse=True)
def _switched_off_afterwards():
    yield
    set_global_proxy("")


class _FakeClient:
    """Records how a client was built; usable where the code enters it as a context."""

    made: list[dict] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _FakeClient.made.append(kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aclose(self):
        return None

    def stream(self, method, url):
        raise httpx.ConnectError("nothing is sent")


@pytest.fixture
def built(monkeypatch):
    """Every httpx.AsyncClient built during the test, as its keyword arguments."""
    _FakeClient.made = []
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    return _FakeClient.made


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("https://api.example.com/v1", GLOBAL),
        ("http://8.8.8.8:8080", GLOBAL),
        ("wss://stream.example.com/socket", GLOBAL),
        ("http://localhost:5000", None),
        ("http://127.0.0.1:8188", None),
        ("http://[::1]:9200", None),
        ("http://192.168.1.20:8188", None),
        ("http://10.0.0.5", None),
        ("http://comfy:8188", None),
        ("http://nas.local:9300", None),
        ("http://localhost.:5000", None),
        ("https://api.example.com./v1", GLOBAL),
        ("claude-code://local", None),
        ("", None),
    ],
)
def test_the_global_proxy_reaches_only_addresses_beyond_this_machine_and_its_network(target, expected):
    set_global_proxy(GLOBAL)
    assert outbound_proxy(target) == expected


def test_a_filled_own_proxy_wins_and_an_empty_one_falls_back_to_the_global_one():
    set_global_proxy(GLOBAL)
    assert outbound_proxy("https://api.example.com", OWN) == OWN
    assert outbound_proxy("http://127.0.0.1:5000", OWN) == OWN
    assert outbound_proxy("https://api.example.com", "") == GLOBAL
    assert outbound_proxy("https://api.example.com", None) == GLOBAL
    assert public_proxy() == GLOBAL
    set_global_proxy("")
    assert outbound_proxy("https://api.example.com", "") is None
    assert outbound_proxy("https://api.example.com", OWN) == OWN
    assert public_proxy() is None


async def test_the_switch_and_its_address_are_settings(client, db):
    answer = await client.put("/api/settings", json={"global_proxy_enabled": True, "global_proxy_url": f"  {GLOBAL} "})
    assert answer.status_code == 200, answer.text
    stored = (await client.get("/api/settings")).json()
    assert bool(stored["global_proxy_enabled"]) is True and stored["global_proxy_url"] == GLOBAL
    assert outbound_proxy("https://api.example.com") == GLOBAL
    # The address alone does nothing: the switch decides.
    assert (await client.put("/api/settings", json={"global_proxy_enabled": False})).status_code == 200
    assert (await client.get("/api/settings")).json()["global_proxy_url"] == GLOBAL
    assert outbound_proxy("https://api.example.com") is None
    refused = await client.put("/api/settings", json={"global_proxy_url": "ftp://host"})
    assert refused.status_code == 422 and "socks5h" in refused.text


def test_model_endpoints_judge_endpoints_and_image_connections_keep_a_filled_proxy():
    from backend.inference.client import LLMClient
    from backend.inference.jev import DecisionClient
    from backend.workflows.image_gen.engine.openai_image_client import OpenAIImageClient

    set_global_proxy(GLOBAL)
    assert LLMClient("https://api.example.com/v1", "key").proxy == GLOBAL
    assert LLMClient("https://api.example.com/v1", "key", proxy=OWN).proxy == OWN
    assert LLMClient("http://127.0.0.1:8080/v1", "key").proxy is None
    assert DecisionClient("https://judge.example.com/v1", "key", "model", timeout=5).proxy == GLOBAL
    assert DecisionClient("https://judge.example.com/v1", "key", "model", timeout=5, proxy=OWN).proxy == OWN
    assert OpenAIImageClient("https://images.example.com/v1", "key").proxy == GLOBAL
    assert OpenAIImageClient("https://images.example.com/v1", "key", proxy=OWN).proxy == OWN
    set_global_proxy("")
    assert LLMClient("https://api.example.com/v1", "key").proxy is None
    assert LLMClient("https://api.example.com/v1", "key", proxy=OWN).proxy == OWN


async def test_a_hosted_image_result_asks_for_the_proxy_by_its_own_address(built):
    from backend.workflows.image_gen.engine.openai_image_client import CloudImageError, OpenAIImageClient

    async def fetched(api: str, result: str, own: str | None = None) -> str | None:
        with pytest.raises(CloudImageError):
            await OpenAIImageClient(api, "key", proxy=own)._fetch(result, timeout=5)
        return built[-1]["proxy"]

    set_global_proxy(GLOBAL)
    # A gateway on this machine hands back the provider's own address for the picture, and that address lies outside.
    assert await fetched("http://127.0.0.1:4000/v1", "https://cdn.example.com/out.png") == GLOBAL
    assert await fetched("https://images.example.com/v1", "https://cdn.example.com/out.png") == GLOBAL
    assert await fetched("http://127.0.0.1:4000/v1", "https://cdn.example.com/out.png", OWN) == OWN
    assert await fetched("https://images.example.com/v1", "https://192.168.1.9/out.png") is None


def test_comfyui_and_the_assistants_web_tools_ask_for_their_own_address(built):
    from backend.features.assistant.tools import web
    from backend.workflows.image_gen.engine.comfy_client import ComfyClient

    set_global_proxy(GLOBAL)
    ComfyClient("https://comfy.example.com")._http(5)
    ComfyClient("http://127.0.0.1:8188")._http(5)
    web._client(pages=True, target="https://example.com/article")
    web._client(pages=False, target="http://localhost:8888")
    web._client(pages=False, target="https://search.example.com")
    assert [made["proxy"] for made in built] == [GLOBAL, None, GLOBAL, None, GLOBAL]


async def test_card_fetches_share_one_client_per_proxy_in_force(built):
    from backend.features.cards import downloader

    async with downloader.http_session():
        direct = downloader._http_client
        async with downloader._client("https://cards.example.com/a.png") as client:
            assert client is direct
        set_global_proxy(GLOBAL)
        async with downloader._client("https://cards.example.com/a.png") as first:
            assert first is not direct and first.kwargs["proxy"] == GLOBAL
        async with downloader._client("https://cards.example.com/b.png") as second:
            assert second is first
        async with downloader._client("http://192.168.1.5/card.png") as local:
            assert local is direct
        set_global_proxy("http://other.example:8080")
        async with downloader._client("https://cards.example.com/a.png") as third:
            assert third is not first and third.kwargs["proxy"] == "http://other.example:8080"
    assert downloader._proxied_clients == {} and downloader._http_client is None
    # Outside the application's lifetime each fetch builds its own client, proxied the same way.
    async with downloader._client("https://cards.example.com/a.png") as alone:
        assert alone.kwargs["proxy"] == "http://other.example:8080"


def test_the_release_download_goes_through_httpx_and_the_proxy(monkeypatch, tmp_path):
    from backend.inference.local_models import release_archive

    made: list[dict] = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "tag_name": "b1",
                "assets": [{"name": "llama.zip", "browser_download_url": "https://github.com/x/llama.zip"}],
            }

        def iter_bytes(self):
            yield b"abc"
            yield b"def"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers):
            return Response()

        def stream(self, method, url, headers):
            return Response()

    monkeypatch.setattr(httpx, "Client", Client)
    set_global_proxy(GLOBAL)
    release = release_archive.github_api("https://api.github.com/repos/x/releases/latest", "agent")
    archive = release_archive.download_asset(release, "llama.zip", tmp_path, "agent")
    assert archive.read_bytes() == b"abcdef"
    assert [(m["proxy"], m["follow_redirects"]) for m in made] == [(GLOBAL, True), (GLOBAL, True)]

    class Failing(Client):
        def get(self, url, headers):
            raise httpx.ConnectError("no route")

    monkeypatch.setattr(httpx, "Client", Failing)
    with pytest.raises(OSError, match="could not be read"):
        release_archive.github_api("https://api.github.com/repos/x/releases/latest", "agent")


def test_hub_downloads_get_the_librarys_own_client_with_the_proxy(monkeypatch):
    from backend.inference.local_models import assets

    class HubClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.event_hooks = kwargs.get("event_hooks", {"request": ["hook"]})
            self.follow_redirects = kwargs.get("follow_redirects", True)
            self.timeout = kwargs.get("timeout", "no-timeout")

    hub = types.SimpleNamespace(factory=None, constants=types.SimpleNamespace(HF_HUB_DISABLE_XET=False))
    hub.get_session = lambda: hub.factory() if hub.factory else HubClient()
    hub.set_client_factory = lambda factory: setattr(hub, "factory", factory)
    monkeypatch.setattr(assets, "_hub_proxy", None)
    monkeypatch.setattr(assets, "_hub_xet_off", None)

    assets._route_hub_downloads(hub)
    assert hub.factory is None, "with the switch off the library keeps its own client"
    assert hub.constants.HF_HUB_DISABLE_XET is False, "and its Xet client"
    set_global_proxy(GLOBAL)
    assets._route_hub_downloads(hub)
    assert hub.constants.HF_HUB_DISABLE_XET is True, "the Xet client takes no proxy, so the HTTP client fetches instead"
    proxied = hub.get_session()
    assert isinstance(proxied, HubClient)
    assert proxied.kwargs == {
        "event_hooks": {"request": ["hook"]},
        "follow_redirects": True,
        "timeout": "no-timeout",
        "proxy": GLOBAL,
    }
    set_global_proxy("")
    assets._route_hub_downloads(hub)
    assert hub.get_session().kwargs["proxy"] is None
    assert hub.constants.HF_HUB_DISABLE_XET is False

    switched_off = types.SimpleNamespace(constants=types.SimpleNamespace(HF_HUB_DISABLE_XET=True))
    monkeypatch.setattr(assets, "_hub_xet_off", None)
    assets._route_hub_downloads(switched_off)
    assert switched_off.constants.HF_HUB_DISABLE_XET is True, "a library that came with Xet off keeps it off"


def test_the_real_hub_library_takes_the_switches_in_a_fresh_process():
    """The library hands out its parts on first use, which a stand-in for it cannot show."""
    pytest.importorskip("huggingface_hub")
    code = (
        "from backend.core.outbound import set_global_proxy\n"
        "from backend.inference.local_models import assets\n"
        "hub = assets._hub()\n"
        "set_global_proxy('http://127.0.0.1:9')\n"
        "assets._route_hub_downloads(hub)\n"
        "print(hub.constants.HF_HUB_DISABLE_XET)\n"
    )
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=BACKEND.parent, timeout=120)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "True"


async def test_the_edge_speech_engine_is_given_the_proxy_in_force(monkeypatch):
    from backend.workflows.errors import WorkflowUnavailableError
    from backend.workflows.tts.engine import edge_adapter
    from backend.workflows.tts.engine.base import SpeakableChunk

    seen: list[tuple] = []
    connectors: list = []

    class SocksConnector:
        """Stands in for aiohttp-socks: remembers its address and whether it was closed for good."""

        closed = False

        @classmethod
        def from_url(cls, url):
            made = cls()
            made.url = url
            connectors.append(made)
            return made

        async def close(self, **kwargs):
            self.closed = True

    class Talk:
        def __init__(self, text, voice, **kwargs):
            self.connector = kwargs["connector"]
            seen.append((kwargs["proxy"], getattr(self.connector, "url", None)))

        async def stream(self):
            if self.connector is not None:
                # edge-tts opens a session per stretch of text, and each closes the connector it was handed.
                await self.connector.close()
                await self.connector.close()
                assert not self.connector.closed, "the connector outlives the sessions of one speech"
            yield {"type": "audio", "data": b"mp3"}

    async def voices(**kwargs):
        seen.append((kwargs["proxy"], getattr(kwargs["connector"], "url", None)))
        return []

    monkeypatch.setattr(edge_adapter.edge_tts, "Communicate", Talk)
    monkeypatch.setattr(edge_adapter.edge_tts, "list_voices", voices)
    monkeypatch.setitem(sys.modules, "aiohttp_socks", types.SimpleNamespace(ProxyConnector=SocksConnector))
    engine = edge_adapter.EdgeTTSAdapter()
    line = [SpeakableChunk(text="Hello.")]

    await engine.synthesize(line, "voice")
    set_global_proxy("http://proxy.example:3128")
    assert (await engine.synthesize(line, "voice")).audio_bytes == b"mp3"
    await engine.list_voices()
    assert seen == [(None, None), ("http://proxy.example:3128", None), ("http://proxy.example:3128", None)]
    assert connectors == [], "an http proxy goes by its address"

    set_global_proxy(GLOBAL)
    assert (await engine.synthesize(line, "voice")).audio_bytes == b"mp3"
    await engine.list_voices()
    assert seen[3:] == [(None, "socks5://127.0.0.1:1080"), (None, "socks5://127.0.0.1:1080")]
    assert [made.closed for made in connectors] == [True, True], "each is closed once the speech or the list is done"

    monkeypatch.setitem(sys.modules, "aiohttp_socks", None)
    with pytest.raises(WorkflowUnavailableError, match="aiohttp-socks"):
        await engine.synthesize(line, "voice")
    assert len(seen) == 5, "without the package nothing connects behind a SOCKS proxy"


def test_the_migration_adds_the_two_settings_columns_once(tmp_path):
    migration = import_module("backend.database.migrations.8007_global_proxy")
    conn = sqlite3.connect(tmp_path / "before.db")
    conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, searxng_url TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT INTO settings (id) VALUES (1)")
    migration.migrate(conn)
    migration.migrate(conn)
    assert conn.execute("SELECT global_proxy_enabled, global_proxy_url FROM settings").fetchone() == (0, "")
    conn.close()


async def test_the_claude_code_child_process_is_given_the_proxy_or_refused(monkeypatch):
    from backend.inference import claude_code

    assert "HTTPS_PROXY" not in claude_code._child_env()
    set_global_proxy("http://proxy.example:3128")
    env = claude_code._child_env()
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == "http://proxy.example:3128"
    # The CLI speaks to http(s) proxies only; behind a SOCKS proxy it must not start and connect directly.
    set_global_proxy(GLOBAL)
    with pytest.raises(claude_code.ClaudeCodeError, match="SOCKS"):
        claude_code._child_env()


async def test_the_page_reader_looks_no_name_up_behind_the_proxy(monkeypatch):
    import asyncio

    from backend.features.assistant.tools import web

    async def lookup(*args, **kwargs):
        raise AssertionError("a name was looked up on this machine although the proxy is on")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    set_global_proxy(GLOBAL)
    await web._refuse_private(httpx.Request("GET", "https://example.com/article"))
    for private in ("http://192.168.1.1/admin", "http://localhost:8899/", "http://printer/status"):
        with pytest.raises(web.ToolFailure, match="private address"):
            await web._refuse_private(httpx.Request("GET", private))


def test_gpu_swap_asks_by_address_where_it_carries_no_proxy(built):
    from backend.inference import gpu_swap

    set_global_proxy(GLOBAL)
    gpu_swap._client(None, gpu_swap.outbound_proxy("https://comfy.example.com"))
    gpu_swap._client(None, gpu_swap.outbound_proxy("http://127.0.0.1:8188"))
    gpu_swap._client(None, gpu_swap.outbound_proxy("https://llm.example.com", OWN))
    assert [made["proxy"] for made in built] == [GLOBAL, None, OWN]


# Where this application may open a connection or start a process that can. Anything new fails the check below, so that it is
# wired to the proxy, or shown to stay on this machine, before it ships.
SOCKET_USERS = {"inference/local_models/llama_server/process.py"}  # picks a free port on this machine
NAME_LOOKUPS = {"core/outbound.py"}  # the one address rule, and only while the proxy is off
HUB_DOWNLOADS = {"inference/local_models/assets.py"}
CHILD_PROCESSES = {
    "inference/claude_code.py",  # the CLI: given the proxy through its environment, refused behind SOCKS
    "inference/local_models/llama_server/process.py",  # local model server, loaded from files on disk
    "inference/local_models/llama_server/binary.py",  # runs the local binary to list devices
    "inference/local_models/zonos_server/binary.py",  # runs the local binary once after download
    "inference/local_models/spark_tts/audio_in.py",  # audio conversion on this machine
}
OTHER_NETWORK_MODULES = {
    "requests",
    "aiohttp",
    "websockets",
    "websocket",
    "urllib3",
    "pycurl",
    "ftplib",
    "smtplib",
    "http.client",
    "urllib.request",
}
# Third-party modules the application imports, each checked for connections of its own: edge_tts and huggingface_hub connect
# by themselves and are given the proxy where they are called, aiohttp_socks is how edge_tts reaches a SOCKS proxy, and the
# others open none. A module that is not listed fails the check below until it has been looked at.
CHECKED_LIBRARIES = {
    "PIL",
    "aiohttp_socks",
    "aiosqlite",
    "edge_tts",
    "fastapi",
    "httpx",
    "huggingface_hub",
    "jsonschema",
    "numpy",
    "onnxruntime",
    "pydantic",
    "regex",
    "soundfile",
    "starlette",
    "typing_extensions",
    "uvicorn",
}
_OWN_AND_STANDARD = set(sys.stdlib_module_names) | {"backend"}
# The calls into edge_tts that connect; each takes an http(s) proxy as `proxy` and a SOCKS proxy as `connector`.
_EDGE_CALLS = {"Communicate", "list_voices"}
_SPAWNS = {"create_subprocess_exec", "create_subprocess_shell", "Popen", "check_output", "check_call"}
_LOOKUPS = {"getaddrinfo", "gethostbyname", "create_connection", "open_connection", "create_datagram_endpoint"}


def _imports(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def test_every_outbound_client_names_its_proxy():
    """A client built without ``proxy=``, or a connection opened another way, would bypass the global proxy."""
    problems: list[str] = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = _imports(tree)
        for module in sorted(imported & OTHER_NETWORK_MODULES):
            problems.append(f"{relative} imports {module}")
        if "socket" in imported and relative not in SOCKET_USERS:
            problems.append(f"{relative} imports socket")
        if any(name.startswith("httpx.") for name in imported):
            problems.append(f"{relative} imports names from httpx; import the module, so that a client it builds is seen here")
        for library in sorted({module.split(".")[0] for module in imported} - CHECKED_LIBRARIES - _OWN_AND_STANDARD):
            problems.append(f"{relative} imports {library}, which has not been checked for connections of its own")
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            called, owner = node.func.attr, node.func.value
            where = f"{relative}:{node.lineno}"
            if isinstance(owner, ast.Name) and owner.id == "httpx":
                if called in ("AsyncClient", "Client"):
                    if relative not in LOOPBACK_ONLY and not any(keyword.arg == "proxy" for keyword in node.keywords):
                        problems.append(f"{where} httpx.{called} without proxy=")
                elif called in ("get", "post", "put", "patch", "delete", "head", "options", "request", "stream"):
                    problems.append(f"{where} httpx.{called} builds a client of its own")
                elif called in ("AsyncHTTPTransport", "HTTPTransport"):
                    problems.append(f"{where} httpx.{called} is a route of its own; give the client proxy= instead")
            if isinstance(owner, ast.Name) and owner.id == "edge_tts" and called in _EDGE_CALLS:
                if not {"proxy", "connector"} <= {keyword.arg for keyword in node.keywords}:
                    problems.append(f"{where} edge_tts.{called} without proxy= and connector=")
            if called in _LOOKUPS and relative not in NAME_LOOKUPS:
                problems.append(f"{where} {called}")
            if called == "hf_hub_download" and relative not in HUB_DOWNLOADS:
                problems.append(f"{where} hf_hub_download")
            spawns = called in _SPAWNS or (called == "run" and isinstance(owner, ast.Name) and owner.id == "subprocess")
            if spawns and relative not in CHILD_PROCESSES:
                problems.append(f"{where} starts a process")
    assert not problems, (
        f"connections that would bypass the global proxy: {problems}. Pass proxy=outbound_proxy(<its address>) to an HTTP "
        "client; anything else has to be shown to stay on this machine, or be given the proxy, and then listed above."
    )


def test_the_names_this_file_patches_are_the_ones_the_code_reads():
    assert sys.modules["httpx"] is httpx
