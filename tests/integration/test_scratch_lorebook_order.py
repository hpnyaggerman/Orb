"""Agentic lorebook with scene direction on: the pick comes first, the Director and the Writer read the same lore, and an
entry is active by keyword, by pick, or by a mention in a picked entry."""

import asyncio
import json

from backend.database import create_lorebook_entry, create_world, update_settings
from backend.pipeline import handle_turn

GATE = "The old gate is watched by the gatekeeper."
KEEPER = "The gatekeeper answers to the guild."
GUILD = "The guild meets at midnight."
HARBOR = "The harbor hides a smuggler."
SMUGGLER = "The smuggler owes a debt."


def _pick(*names):
    call = {"name": "select_lorebook", "arguments": {"selected_lorebook_entries": list(names)}}
    return {"tool_calls": [{"type": "function", "function": call}]}


def _direct(**arguments):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **arguments}}}]


def _text(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append(content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content))
    return "\n".join(out)


async def _scene(client):
    world = await create_world({"name": "World", "is_global": True})
    for entry in (
        {"name": "Old Gate", "content": GATE, "keywords": ["portcullis"]},
        {"name": "Gatekeeper", "content": KEEPER, "keywords": ["gatekeeper"]},
        {"name": "Guild", "content": GUILD, "keywords": ["guild"]},
        {"name": "Harbor", "content": HARBOR, "keywords": ["harbor"]},
        {"name": "Smuggler", "content": SMUGGLER, "keywords": ["smuggler"]},
    ):
        await create_lorebook_entry(world["id"], entry)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await update_settings({"agentic_lorebook_enabled": 1, "enable_agent": 1, "enabled_tools": {"direct_scene": True}})
    card_id = await client.create("/api/characters", json={"name": "Aria", "first_mes": "The path is quiet."})
    return await client.create("/api/conversations", json={"character_card_id": card_id})


async def test_the_pick_comes_first_and_both_readers_get_the_lore_it_activates(client, db, llm_mock):
    cid = await _scene(client)
    llm_mock.enqueue_workflow(_pick("Old Gate"))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("We set out.")
    events = [event async for event in handle_turn(cid, "We walk to the harbor.")]

    calls = [call for call in llm_mock.captured if call["pass"] in ("workflow", "director", "writer")]
    assert [call["pass"] for call in calls] == ["workflow", "director", "writer"]
    assert calls[0]["tool_choice"]["function"]["name"] == "select_lorebook"
    # The pick asks for every entry that bears on the scene and does not claim to control activation alone.
    asked = _text(calls[0]) + json.dumps(calls[0]["tools"])
    assert "select every entry that bears on the scene" in asked and "Select every lorebook entry" in asked
    assert "fully controls activation" not in asked and "leave the selection empty" not in asked.lower()
    director, writer = _text(calls[1]), _text(calls[2])
    # Active: the pick, the entry its text mentions, and the entry whose keyword is in the user's message. Not active: an
    # entry mentioned only by a linked entry, or only by a keyword-activated one.
    for reader in (director, writer):
        assert GATE in reader and KEEPER in reader and HARBOR in reader
        assert GUILD not in reader and SMUGGLER not in reader

    def block(reader):
        start = reader.index("**Lorebook**")
        return reader[start : max(reader.index(text) + len(text) for text in (GATE, KEEPER, HARBOR))]

    assert block(director) == block(writer)
    done = next(event["data"] for event in events if event.get("event") == "director_done")
    assert [call["name"] for call in done["tool_calls"]] == ["select_lorebook", "direct_scene"]
    order = [event["event"] if event.get("event") != "step_start" else "step:" + event["data"]["step"] for event in events]
    assert order.index("step:lorebook") < order.index("director_start")


async def test_a_stop_during_the_pick_ends_the_director_stage(client, db, llm_mock):
    cid = await _scene(client)
    gate = llm_mock.gate("workflow")
    llm_mock.enqueue_workflow(_pick("Old Gate"))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("We set out.")

    async def turn():
        return [event async for event in handle_turn(cid, "We walk to the harbor.", abort_token=llm_mock.abort_token)]

    task = asyncio.create_task(turn())
    await asyncio.wait_for(gate.reached.wait(), 10)
    llm_mock.abort_token.abort()
    gate.release.set()
    events = await asyncio.wait_for(task, 10)
    assert [call["pass"] for call in llm_mock.captured if call["pass"] in ("director", "writer")] == []
    assert not any(event.get("event") == "director_start" for event in events)


async def test_a_failed_pick_leaves_the_lore_keywords_alone_activate(client, db, llm_mock):
    cid = await _scene(client)
    llm_mock.fail("workflow", RuntimeError("Selection unavailable"))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("We set out.")
    events = [event async for event in handle_turn(cid, "We walk to the harbor.")]

    director = next(_text(call) for call in llm_mock.captured if call["pass"] == "director")
    writer = next(_text(call) for call in llm_mock.captured if call["pass"] == "writer")
    for reader in (director, writer):
        assert HARBOR in reader and GATE not in reader and KEEPER not in reader
    assert any("lorebook" in str(event.get("data", "")).lower() and event.get("event") in ("warning", "step_warning", "notice") for event in events), [event.get("event") for event in events]
