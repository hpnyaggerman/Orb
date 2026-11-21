"""Round 2, U1 option B: Agent calls made after the reply get the Writer's message without what is hidden from the Director."""

import backend.database as dbmod
from backend.pipeline import handle_turn


def _texts(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append((message["role"], content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)))
    return out


async def test_filtered_replay(client, db, llm_mock):
    cid = "conv-optb"
    await dbmod.create_conversation(cid, "optb", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Unresolved plot threads.",
        "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"})
    assert made.status_code == 200, made.text
    feedback = await client.post("/api/interactive-fragments", json={
        "field_type": "feedback", "id": "pace", "label": "Pace", "description": "How the pacing felt.", "injection_label": "Pace"})
    print("OPTB feedback fragment created:", feedback.status_code)
    url = f"/api/conversations/{cid}/state"
    for text in ("The key is missing.", "Mira distrusts the captain.", "The gate closes at dusk."):
        assert (await client.post(url, json={"fragment_id": "threads", "op": "add", "text": text})).status_code == 200
    path = await dbmod.get_messages(cid)
    entries = (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("threads")
    assert (await client.post(url, json={"fragment_id": "threads", "op": "hide_director", "entry_id": entries[1].entry_id})).status_code == 200
    llm_mock.enqueue_director([{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": []}}}])
    llm_mock.enqueue_writer("She searches the deck and finds nothing but rope.")
    llm_mock.enqueue_state([{"type": "function", "function": {"name": "update_state", "arguments": {}}}])
    llm_mock.enqueue_feedback([{"type": "function", "function": {"name": "give_feedback", "arguments": {"pace": "Fine."}}}])
    events = [ev async for ev in handle_turn(cid, "hello")]
    print("OPTB passes:", [c["pass"] for c in llm_mock.captured], "| warnings:", [e["data"] for e in events if e.get("event") in ("warning", "error")][:3])
    secret = "Mira distrusts the captain."
    for call in llm_mock.captured:
        texts = _texts(call)
        print(f"OPTB pass={call['pass']}: hidden entry in messages {[i for i, (_, t) in enumerate(texts) if secret in t]} of {len(texts)}")
    writer_msg = _texts([c for c in llm_mock.captured if c["pass"] == "writer"][-1])[-1][1]
    state_call = _texts([c for c in llm_mock.captured if c["pass"] == "state"][-1])
    replay = state_call[-3][1]
    same = next((i for i, (a, b) in enumerate(zip(writer_msg, replay)) if a != b), min(len(writer_msg), len(replay)))
    print("OPTB Writer message:", len(writer_msg), "characters; the copy sent after the reply:", len(replay), "; identical up to character", same)
    print("OPTB text from the first difference, Writer:", repr(writer_msg[same - 60:same + 90]))
    print("OPTB text from the first difference, copy:  ", repr(replay[same - 60:same + 90]))
    print("OPTB state update's own lines:", [line for line in state_call[-1][1].split("\n") if "[e" in line or "hidden" in line])
    print("OPTB whole Writer message:", repr(writer_msg))
    assert secret in writer_msg and secret not in replay
