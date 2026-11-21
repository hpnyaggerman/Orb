"""Round 2, T1: turn tags on list entries, as the Director, the Writer and the state update receive them."""

import backend.database as dbmod
from backend.pipeline import handle_turn


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _text(llm_mock, name, index=-1):
    content = [c for c in llm_mock.captured if c["pass"] == name][index]["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


def _lines(text, *needles):
    return [line for line in text.split("\n") if any(needle in line for needle in needles)]


async def test_turn_tags(client, db, llm_mock):
    cid = "conv-tags"
    await dbmod.create_conversation(cid, "tags", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    for fid, label, update in (("threads", "Threads", "after_reply"), ("clues", "Clues", "before_writer")):
        made = await client.post("/api/interactive-fragments", json={
            "field_type": "state", "state_inject": "both", "id": fid, "label": label, "description": f"The {fid}.",
            "injection_label": label, "state_mode": "entries", "state_update": update})
        assert made.status_code == 200, made.text
    url = f"/api/conversations/{cid}/state"

    async def turn(message, after=None, before=None):
        llm_mock.enqueue_director(_direct())
        llm_mock.enqueue_state(_state_call(**(before or {})))
        llm_mock.enqueue_writer("Reply.")
        llm_mock.enqueue_state(_state_call(**(after or {})))
        return [ev async for ev in handle_turn(cid, message)]

    await turn("one", after={"threads": ["The key is missing."]})
    await turn("two", after={"threads": ["Mira distrusts the captain."]})
    path = await dbmod.get_messages(cid)
    print("TAGS turn_index of the messages:", [(m["role"], m["turn_index"]) for m in path])
    view = await dbmod.fold_path_state(cid, [m["id"] for m in path])
    first = view.active("threads")[0]
    print("TAGS entries after two turns:", [(e.text, e.first_turn, e.turn) for e in view.active("threads")])
    edited = await client.post(url, json={"fragment_id": "threads", "op": "revise", "entry_id": first.entry_id, "text": "The key is still missing."})
    assert edited.status_code == 200, edited.text
    panel = (await client.get(url)).json()
    print("TAGS panel entry keys:", sorted(next(f for f in panel["fragments"] if f["fragment_id"] == "threads")["entries"][0]))

    await turn("three", before={"clues": ["A torn map."]})
    for name, index in (("director", -1), ("writer", -1), ("state", -1)):
        print(f"TAGS [first recorded] {name}:", _lines(_text(llm_mock, name, index), "key is", "Mira", "torn map"))
    assert "- The key is still missing. (turn " in _text(llm_mock, "writer")
    assert "- A torn map. (this turn)" in _text(llm_mock, "writer")

    await client.put("/api/settings", json={"state_turn_tag": "edit"})
    await turn("four")
    for name, index in (("director", -1), ("writer", -1), ("state", -1)):
        print(f"TAGS [last edit] {name}:", _lines(_text(llm_mock, name, index), "key is", "Mira", "torn map"))
    rows = await db.all("SELECT op, message_id FROM fragment_state_events WHERE conversation_id = ? ORDER BY id", (cid,))
    print("TAGS stored rows (op, message):", [(r["op"], r["message_id"]) for r in rows])
