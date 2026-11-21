"""Round 2 re-check: turn numbers of entries after Compress History, and of a correction carried by a regeneration."""

import backend.database as dbmod
from backend.pipeline import handle_regenerate, handle_turn


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _direct():
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": []}}}]


async def _view(cid):
    path = await dbmod.get_messages(cid)
    view = await dbmod.fold_path_state(cid, [m["id"] for m in path])
    return path, view


async def test_turn_numbers(client, db, llm_mock):
    cid = "conv-compress-tags"
    await dbmod.create_conversation(cid, "tags", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Threads.",
        "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"})
    assert made.status_code == 200, made.text

    async def turn(message, after=None):
        llm_mock.enqueue_director(_direct())
        llm_mock.enqueue_writer("Reply to " + message)
        llm_mock.enqueue_state(_state_call(**(after or {})))
        return [ev async for ev in handle_turn(cid, message)]

    await turn("one", {"threads": ["The key is missing."]})
    await turn("two", {"threads": ["Mira distrusts the captain."]})
    await turn("three")
    await turn("four")
    path, view = await _view(cid)
    print("CT before compress: messages", [(m["role"], m["turn_index"]) for m in path])
    print("CT before compress: entries", [(e.text, e.first_turn, e.turn) for e in view.active("threads")])
    resp = await client.post(f"/api/conversations/{cid}/compress", json={"summary": "So far.", "keep_count": 2})
    print("CT compress answered", resp.status_code)
    cid = resp.json()["new_conversation_id"]
    path, view = await _view(cid)
    print("CT after compress: messages", [(m["role"], m["turn_index"], (m["content"] or "")[:12]) for m in path])
    print("CT after compress: entries", [(e.text, e.first_turn, e.turn) for e in view.active("threads")])
    await turn("five")
    writer = [c for c in llm_mock.captured if c["pass"] == "writer"][-1]["messages"][-1]["content"]
    writer = writer if isinstance(writer, str) else "\n".join(p.get("text", "") for p in writer)
    print("CT Writer's lines after compress:", [line for line in writer.split("\n") if line.startswith("- ")])
    # a correction made on the latest reply, then that reply regenerated
    path, view = await _view(cid)
    first = view.active("threads")[0]
    url = f"/api/conversations/{cid}/state"
    assert (await client.post(url, json={"fragment_id": "threads", "op": "revise", "entry_id": first.entry_id, "text": "The key is still missing."})).status_code == 200
    last_reply = [m for m in path if m["role"] == "assistant"][-1]
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("Another reply.")
    llm_mock.enqueue_state(_state_call())
    _ = [ev async for ev in handle_regenerate(cid, last_reply["id"])]
    writer = [c for c in llm_mock.captured if c["pass"] == "writer"][-1]["messages"][-1]["content"]
    writer = writer if isinstance(writer, str) else "\n".join(p.get("text", "") for p in writer)
    print("CT Writer's lines during the regeneration (default: first recorded):", [line for line in writer.split("\n") if line.startswith("- ")])
    path, view = await _view(cid)
    print("CT after the regeneration: entries", [(e.text, e.first_turn, e.turn) for e in view.active("threads")], "| last message turn", path[-1]["turn_index"])
