"""Round 2, U1: the exact text an after-reply state update receives for an entry hidden from the Director alone."""

import backend.database as dbmod
from backend.pipeline import handle_turn


def _texts(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append((message["role"], content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)))
    return out


async def test_text(client, db, llm_mock):
    cid = "conv-u1-text"
    await dbmod.create_conversation(cid, "u1", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Unresolved plot threads.",
        "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"})
    assert made.status_code == 200, made.text
    url = f"/api/conversations/{cid}/state"
    for text in ("The key is missing.", "Mira distrusts the captain."):
        assert (await client.post(url, json={"fragment_id": "threads", "op": "add", "text": text})).status_code == 200
    path = await dbmod.get_messages(cid)
    first = (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("threads")[0].entry_id
    assert (await client.post(url, json={"fragment_id": "threads", "op": "hide_director", "entry_id": first})).status_code == 200
    llm_mock.enqueue_director([{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": []}}}])
    llm_mock.enqueue_writer("She searches the deck.")
    llm_mock.enqueue_state([{"type": "function", "function": {"name": "update_state", "arguments": {}}}])
    _ = [ev async for ev in handle_turn(cid, "hello")]
    state_call = [c for c in llm_mock.captured if c["pass"] == "state"][-1]
    texts = _texts(state_call)
    print("U1TEXT roles of the state update's messages:", [r for r, _ in texts])
    replay = texts[-3][1]
    block = replay[replay.index("**Current State**"):]
    print("U1TEXT replayed Writer request, state block:", repr(block[:block.index("**Do not use")].strip() if "**Do not use" in block else block[:300]))
    request = texts[-1][1]
    section = request[request.index("Threads --"):request.index("Add only new entries")]
    print("U1TEXT state update's own request:", repr(section.strip()))
    director = [c for c in llm_mock.captured if c["pass"] == "director"][-1]
    print("U1TEXT the Director's request mentions the hidden entry:", any("The key is missing." in t for _, t in _texts(director)))
