"""A Checkpoint copies the rows of the latest message as the draft they are, so that undoing a manual change in the copy
stores nothing there, as it would in the original."""

import backend.database as dbmod
from backend.pipeline import handle_turn

TEXT = "The key is missing."


def _call(name, **arguments):
    return [{"type": "function", "function": {"name": name, "arguments": arguments}}]


async def _rows(db, cid):
    rows = await db.all("SELECT op, text, manual FROM fragment_state_events WHERE conversation_id = ? ORDER BY id", (cid,))
    return [(row["op"], row["text"], row["manual"]) for row in rows]


async def test_a_checkpoint_copies_a_draft_as_a_draft(client, db, llm_mock):
    cid = "conv-checkpoint-draft"
    await dbmod.create_conversation(cid, "spec", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    made = await client.post(
        "/api/interactive-fragments",
        json={
            "field_type": "state",
            "state_inject": "both",
            "id": "threads",
            "label": "Threads",
            "description": "Threads.",
            "injection_label": "Threads",
            "state_mode": "entries",
            "state_update": "after_reply",
        },
    )
    assert made.status_code == 200, made.text

    async def op(conversation, name, **extra):
        answer = await client.post(f"/api/conversations/{conversation}/state", json={"fragment_id": "threads", "op": name, **extra})
        assert answer.status_code == 200, (name, answer.status_code, answer.text)

    await op(cid, "add", text=TEXT)
    llm_mock.enqueue_director(_call("direct_scene", moods=[]))
    llm_mock.enqueue_writer("Reply.")
    llm_mock.enqueue_state(_call("update_state"))
    _ = [event async for event in handle_turn(cid, "go on")]
    state = (await client.get(f"/api/conversations/{cid}/state")).json()
    entry = next(f for f in state["fragments"] if f["fragment_id"] == "threads")["entries"][0]["entry_id"]
    # A retire on the latest message is a draft: undone before the next message, it leaves nothing.
    await op(cid, "retire", entry_id=entry)
    assert await _rows(db, cid) == [("add", TEXT, 1), ("retire", TEXT, 1)]

    made = await client.post(f"/api/conversations/{cid}/checkpoint", json={"title": "Copy"})
    assert made.status_code == 200, made.text
    copy = made.json()["id"]
    assert await _rows(db, copy) == [("add", TEXT, 1), ("retire", TEXT, 1)]
    await op(copy, "unretire", entry_id=entry)
    assert await _rows(db, copy) == [("add", TEXT, 1)], await _rows(db, copy)
    # The original is untouched.
    assert await _rows(db, cid) == [("add", TEXT, 1), ("retire", TEXT, 1)]
