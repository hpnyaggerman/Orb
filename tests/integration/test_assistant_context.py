"""The size of the assistant's conversation is a setting: how much of it the model is sent before the oldest requests go."""

import importlib
import sqlite3

import pytest

from backend.database import get_settings
from backend.features.assistant import AssistantUnavailable, RequestMark, Transcript, run_assistant, session
from backend.features.assistant.contracts import (
    MAX_CONTEXT_TOKENS,
    MAX_OUTPUT_TOKENS,
    MIN_CONTEXT_TOKENS,
    AssistantTool,
    ToolArguments,
    ToolOutput,
    ViewContext,
)
from backend.inference import LLMClient
from tests.integration.test_assistant import RUN, _body, _call, _reply, frames

_GATHERED = "This request gathered more than the assistant can hold at once. Ask for less at a time."


def _held(count, chars):
    """A conversation of *count* answered requests named r1 to rN, each answer *chars* long."""
    messages = tuple(
        message
        for number in range(1, count + 1)
        for message in ({"role": "user", "content": f"request {number}"}, {"role": "assistant", "content": "x" * chars})
    )
    return Transcript(messages, "model", "endpoint", tuple(RequestMark(f"r{number}") for number in range(1, count + 1)))


async def _ask(client, monkeypatch, transcript):
    """Send one request on top of *transcript*: the request the stream names as the oldest kept, None when nothing was
    dropped, and the requests the model was sent, oldest first."""
    sent = []

    async def complete(self, **kwargs):
        sent.append(kwargs["messages"])
        yield _reply("Seen.")

    monkeypatch.setattr(LLMClient, "complete", complete)
    body = _body("And now?")
    session.hold_transcript(body["session"], transcript)
    events = frames(await client.post_checked(RUN, json={**body, "request_id": "next"}))
    assert events[-1] == ("done", {"reason": "reply", "message": ""})
    kept = [data["request_id"] for event, data in events if event == "trimmed"]
    assert len(kept) <= 1
    requests = [message["content"] for message in sent[-1] if message["role"] == "user"]
    return (kept[0] if kept else None), [text for text in requests if text.startswith("request ")]


async def _size(client, tokens):
    await client.put_checked("/api/settings", json={"assistant_context_tokens": tokens})


async def test_the_size_starts_at_the_80000_characters_it_was_fixed_at(client, monkeypatch):
    assert (await get_settings())["assistant_context_tokens"] == 20_000
    assert await _ask(client, monkeypatch, _held(2, 38_000)) == (None, ["request 1", "request 2"])
    assert await _ask(client, monkeypatch, _held(2, 42_000)) == ("r2", ["request 2"])


async def test_a_larger_size_keeps_a_conversation_the_default_would_cut(client, monkeypatch):
    conversation = _held(3, 30_000)
    assert await _ask(client, monkeypatch, conversation) == ("r3", ["request 3"])
    await _size(client, 40_000)
    assert await _ask(client, monkeypatch, conversation) == (None, ["request 1", "request 2", "request 3"])


async def test_past_the_size_the_oldest_requests_go_until_a_quarter_of_it_is_free(client, monkeypatch):
    await _size(client, 40_000)
    # 180,000 characters against 160,000: four requests would leave less than a quarter free, three do.
    assert await _ask(client, monkeypatch, _held(6, 30_000)) == ("r4", ["request 4", "request 5", "request 6"])


async def test_a_smaller_size_cuts_sooner(client, monkeypatch):
    conversation = _held(3, 7_000)
    assert (await _ask(client, monkeypatch, conversation))[0] is None
    await _size(client, MIN_CONTEXT_TOKENS)
    assert await _ask(client, monkeypatch, conversation) == ("r3", ["request 3"])


class _Page(ToolArguments):
    page: int


async def _read_page(args: _Page) -> ToolOutput:
    return ToolOutput({"page": args.page, "text": "x" * 5_500}, f"Read page {args.page}.")


_READER = AssistantTool("read_page", "Read one page of a long text.", _Page, "read", _read_page)


async def _run(monkeypatch, settings, *, request="Read it all.", pages=3):
    """One request to a model that reads *pages* pages and then answers: the run's events."""
    script = [*(_call("read_page", {"page": page}) for page in range(1, pages + 1)), _reply("Read.")]

    async def complete(self, **kwargs):
        yield script.pop(0)

    monkeypatch.setattr(LLMClient, "complete", complete)
    client = LLMClient("http://127.0.0.1:9/v1")
    run = run_assistant(client, "m", settings=settings, tools=[_READER], request=request, view=ViewContext("library"))
    return [event async for event in run]


async def test_one_request_that_gathers_more_than_the_size_ends_there(client, monkeypatch):
    settings = await get_settings()
    events = await _run(monkeypatch, settings)
    assert events[-1] == {"type": "done", "reason": "reply", "message": ""}
    # Three results of 5,500 characters pass 16,000; the third is the last the request gets.
    events = await _run(monkeypatch, {**settings, "assistant_context_tokens": MIN_CONTEXT_TOKENS})
    assert len([event for event in events if event["type"] == "tool_result"]) == 3
    assert events[-1] == {"type": "done", "reason": "limit", "message": _GATHERED}


async def test_a_request_longer_than_the_size_is_refused_before_the_model_is_asked(client, monkeypatch):
    settings = await get_settings()
    long = "x" * 17_000
    events = await _run(monkeypatch, settings, request=long, pages=0)
    assert events[-1]["reason"] == "reply"
    with pytest.raises(AssistantUnavailable, match="too long for the assistant"):
        await _run(monkeypatch, {**settings, "assistant_context_tokens": MIN_CONTEXT_TOKENS}, request=long, pages=0)


async def test_one_message_may_take_half_the_size_and_a_longer_one_leaves_the_conversation_alone(client, monkeypatch):
    sent = []

    async def complete(self, **kwargs):
        sent.append(kwargs["messages"])
        yield _reply("Seen.")

    monkeypatch.setattr(LLMClient, "complete", complete)
    body = _body("x" * 40_000)
    events = frames(await client.post_checked(RUN, json=body))
    assert events[-1] == ("done", {"reason": "reply", "message": ""}) and "x" * 40_000 in sent[-1][-1]["content"]
    held = await session.held_transcript(body["session"])
    refused = await client.post(RUN, json={**body, "text": "x" * 40_001})
    assert refused.status_code == 422 and "40,001 characters" in refused.text and "up to 40,000" in refused.text
    assert await session.held_transcript(body["session"]) == held and len(sent) == 1
    # A larger size takes a longer message, sent whole.
    await _size(client, 100_000)
    events = frames(await client.post_checked(RUN, json={**body, "text": "y" * 150_000}))
    assert events[-1] == ("done", {"reason": "reply", "message": ""}) and "y" * 150_000 in sent[-1][-1]["content"]
    assert (await client.post(RUN, json={**body, "text": "y" * 200_001})).status_code == 422


@pytest.mark.parametrize("tokens", [MIN_CONTEXT_TOKENS, 120_000, MAX_CONTEXT_TOKENS])
async def test_the_setting_takes_a_size_within_its_bounds(client, tokens):
    await _size(client, tokens)
    assert (await client.get_json("/api/settings"))["assistant_context_tokens"] == tokens


@pytest.mark.parametrize("tokens", [MIN_CONTEXT_TOKENS - 1, MAX_CONTEXT_TOKENS + 1, 0, -20_000, 20_000.5, "many", None])
async def test_the_setting_refuses_a_size_outside_its_bounds(client, tokens):
    response = await client.put("/api/settings", json={"assistant_context_tokens": tokens, "assistant_reasoning": True})
    assert response.status_code == 422
    # Nothing of the refused save is stored.
    stored = await client.get_json("/api/settings")
    assert (stored["assistant_context_tokens"], stored["assistant_reasoning"]) == (20_000, 0)


def test_the_bounds_are_4000_and_two_million_tokens():
    assert (MIN_CONTEXT_TOKENS, MAX_CONTEXT_TOKENS) == (4_000, 2_000_000)


def test_the_migration_gives_an_earlier_database_the_default_size(tmp_path):
    conn = sqlite3.connect(tmp_path / "earlier.db")
    conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, assistant_reasoning INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO settings (id) VALUES (1)")
    migrate = importlib.import_module("backend.database.migrations.8009_assistant_context_tokens").migrate
    migrate(conn)
    conn.execute("UPDATE settings SET assistant_context_tokens = 64000")
    # A second run finds the column and leaves the stored size alone.
    migrate(conn)
    assert conn.execute("SELECT assistant_context_tokens FROM settings").fetchall() == [(64_000,)]
    fresh = sqlite3.connect(tmp_path / "empty.db")
    migrate(fresh)
    assert fresh.execute("SELECT name FROM sqlite_master").fetchall() == []


async def test_every_call_may_write_20000_tokens_whatever_the_agent_lane_allows(client, monkeypatch):
    sent = []

    async def complete(self, **kwargs):
        sent.append(kwargs.get("max_tokens"))
        yield ({"type": "done", "message": {"content": "", "finish_reason": "length"}} if len(sent) < 3 else _reply("Done."))

    monkeypatch.setattr(LLMClient, "complete", complete)
    settings = {**(await get_settings()), "agent_max_tokens": 4096, "max_tokens": 4096}
    client_ = LLMClient("http://127.0.0.1:9/v1")
    run = run_assistant(client_, "m", settings=settings, tools=[_READER], request="Hi.", view=ViewContext("library"))
    with pytest.raises(AssistantUnavailable, match="assistant's output limit of 20,000 tokens"):
        [event async for event in run]
    assert MAX_OUTPUT_TOKENS == 20_000 and sent == [20_000, 20_000]
