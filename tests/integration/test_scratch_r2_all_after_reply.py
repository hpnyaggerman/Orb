"""Every call made after the reply, with an entry hidden from the Director only: the Writer's message has it, no later call does."""

import backend.database as dbmod
from backend.pipeline import handle_turn

SECRET = "Mira distrusts the captain."


def _texts(call):
    out = []
    for message in call["messages"]:
        content = message.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.append("\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict)))
        else:
            out.append("")
    return out


def _kind(call):
    choice = call.get("tool_choice")
    name = choice.get("function", {}).get("name") if isinstance(choice, dict) else ""
    return f"{call['pass']}:{name}" if name else call["pass"]


async def test_no_call_after_the_reply_is_sent_the_hidden_entry(client, db, llm_mock):
    world = await client.post_json("/api/worlds", json={"name": "Gorge"})
    await client.post(f"/api/worlds/{world['id']}/entries", json={"name": "The Bridge", "content": "A stone bridge.", "keywords": ["bridge"]})
    await client.put(f"/api/worlds/{world['id']}/dynamic", json={"enabled": True})
    card = await client.post_json("/api/characters", json={"name": "Guide"})
    await client.put(f"/api/characters/{card['id']}", json={"world_id": world["id"]})
    cid = "conv-all-after"
    await dbmod.create_conversation(cid, "chat", "Guide", "a scenario", character_card_id=card["id"])
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True, "editor_apply_patch": True}})
    for body in (
        {"field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Unresolved plot threads.",
         "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"},
        {"field_type": "feedback", "id": "pace", "label": "Pace", "description": "How the pacing felt.", "injection_label": "Pace"},
        {"field_type": "post_processing", "id": "soften", "label": "Soften", "description": "Soften the first line.",
         "injection_label": "Soften", "required": False, "enabled": True, "sort_order": 8, "post_processing_gate": ""},
    ):
        made = await client.post("/api/interactive-fragments", json=body)
        assert made.status_code == 200, made.text
    url = f"/api/conversations/{cid}/state"
    for text in ("The key is missing.", SECRET, "The gate closes at dusk."):
        assert (await client.post(url, json={"fragment_id": "threads", "op": "add", "text": text})).status_code == 200
    path = await dbmod.get_messages(cid)
    entries = (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("threads")
    hidden = next(e for e in entries if e.text == SECRET)
    assert (await client.post(url, json={"fragment_id": "threads", "op": "hide_director", "entry_id": hidden.entry_id})).status_code == 200

    llm_mock.enqueue_director([{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": []}}}])
    llm_mock.enqueue_writer("Her voice was barely a whisper. His answer was barely a whisper.")
    llm_mock.enqueue_editor({"role": "assistant", "content": "", "tool_calls": [{"id": "audit1", "type": "function", "function": {
        "name": "editor_apply_patch", "arguments": {"patches": [{"id": 1, "replace": "She whispered."}, {"id": 2, "replace": "He whispered back."}]}}}]})
    llm_mock.enqueue_post_processing([{"id": "p1", "type": "function", "function": {
        "name": "editor_find_replace", "arguments": {"patches": [{"find": "She whispered.", "replace": "She spoke softly."}]}}}])
    llm_mock.enqueue_feedback([{"type": "function", "function": {"name": "give_feedback", "arguments": {"pace": "Fine."}}}])
    llm_mock.enqueue_state([{"type": "function", "function": {"name": "update_state", "arguments": {}}}])
    llm_mock.enqueue_world_change([{"type": "function", "function": {"name": "propose_world_changes", "arguments": {"summary": "s", "operations": []}}}])
    events = [ev async for ev in handle_turn(cid, "I cross the bridge")]
    print("ALL warnings:", [e["data"] for e in events if e.get("event") in ("warning", "error")][:4])

    seen = []
    for call in llm_mock.captured:
        texts = _texts(call)
        where = [i for i, t in enumerate(texts) if SECRET in t]
        seen.append((_kind(call), len(texts), where))
        print(f"ALL call={_kind(call)} messages={len(texts)} hidden entry in messages {where}")
    kinds = [k for k, _, _ in seen]
    writer = [s for s in seen if s[0].startswith("writer")]
    assert writer and all(where for _, _, where in writer), "the Writer is sent the entry"
    later = seen[kinds.index(writer[-1][0]) + 1:]
    print("ALL calls after the Writer:", [k for k, _, _ in later])
    assert len(later) >= 5, later
    assert all(not where for _, _, where in later), later
    assert all(not where for k, _, where in seen if k.startswith("director")), seen
