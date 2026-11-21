"""Where state entries sit in the requests of one turn, and how much the calls after the reply share with the Writer's request."""

import backend.database as dbmod
from backend.pipeline import handle_turn

SECRET = "Mira distrusts the captain."


def _text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return ""


def _common(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


async def test_positions(client, db, llm_mock):
    world = await client.post_json("/api/worlds", json={"name": "Gorge"})
    lore = "The stone bridge spans the gorge. " * 12
    await client.post(f"/api/worlds/{world['id']}/entries", json={"name": "The Bridge", "content": lore, "keywords": ["bridge"]})
    card = await client.post_json("/api/characters", json={"name": "Guide"})
    await client.put(f"/api/characters/{card['id']}", json={"world_id": world["id"]})
    cid = "conv-positions"
    await dbmod.create_conversation(cid, "chat", "Guide", "a scenario", character_card_id=card["id"])
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    await dbmod.add_message(cid, "user", "An earlier message about the bridge.", 1, advance_leaf=True)
    await dbmod.add_message(cid, "assistant", "An earlier reply.", 2, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    for row in (await client.get("/api/fragments")).json():
        await client.put(f"/api/fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    mood = await client.post("/api/fragments", json={"id": "taut_scene", "label": "Taut", "description": "A tense scene.",
                                                     "prompt_text": "Write with short, tense sentences. " * 6, "negative_prompt": ""})
    assert mood.status_code == 200, mood.text
    for body in (
        {"field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Unresolved plot threads.",
         "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"},
        {"field_type": "feedback", "id": "pace", "label": "Pace", "description": "How the pacing felt.", "injection_label": "Pace"},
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

    llm_mock.enqueue_director([{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": ["taut_scene"]}}}])
    llm_mock.enqueue_writer("She steps onto the bridge and feels it sway. " * 8)
    llm_mock.enqueue_feedback([{"type": "function", "function": {"name": "give_feedback", "arguments": {"pace": "Fine."}}}])
    llm_mock.enqueue_state([{"type": "function", "function": {"name": "update_state", "arguments": {}}}])
    user_text = "I cross the bridge carefully, watching the planks. " * 3
    _ = [ev async for ev in handle_turn(cid, user_text)]

    calls = {c["pass"]: c for c in llm_mock.captured}
    for name in ("director", "writer", "feedback", "state"):
        msgs = calls[name]["messages"]
        print(f"POS {name}: {len(msgs)} messages, roles {[m['role'] for m in msgs]}, sizes {[len(_text(m)) for m in msgs]}")
    writer = calls["writer"]["messages"]
    wtext = _text(writer[-1])
    marks = [("lore block", "The stone bridge spans"), ("scene direction", "Write with short, tense"), ("Current State heading", "**Current State**"),
             ("entry 1", "- The key is missing."), ("entry 2, hidden from the Director", "- " + SECRET), ("entry 3", "- The gate closes at dusk."),
             ("tool notice", "**Do not use tool"), ("the user's text", "I cross the bridge carefully")]
    print(f"POS the Writer's last message is {len(wtext)} characters; the request before it is {sum(len(_text(m)) for m in writer[:-1])} characters in {len(writer) - 1} messages")
    for label, needle in marks:
        at = wtext.find(needle)
        print(f"POS   {label}: starts at character {at} of {len(wtext)}" if at >= 0 else f"POS   {label}: not in the Writer's message")
    dtext = _text(calls["director"]["messages"][-1])
    for label, needle in marks[:6]:
        at = dtext.find(needle)
        print(f"POS   Director's last message ({len(dtext)} characters): {label} " + (f"starts at character {at}" if at >= 0 else "absent"))
    for name in ("feedback", "state"):
        msgs = calls[name]["messages"]
        same_before = all(_text(a) == _text(b) for a, b in zip(writer[:-1], msgs[: len(writer) - 1]))
        replay = _text(msgs[len(writer) - 1])
        shared = _common(wtext, replay)
        print(f"POS {name}: messages before the Writer's message identical to the Writer's request: {same_before}; "
              f"its copy of the Writer's message is {len(replay)} characters and equals the Writer's for the first {shared} characters; "
              f"after that point the call sends {len(replay) - shared} characters of that message, {len(_text(msgs[-2]))} of the reply and {len(_text(msgs[-1]))} of its own request")
