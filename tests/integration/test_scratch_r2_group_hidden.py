"""Round 2 re-check: an entry hidden from the Director only, in a group exchange (shared Director and individual speakers)."""

import pytest

import backend.database as dbmod
from backend.database import get_messages, update_settings

_PLAN = ["aria - Notice the trail", "kael - Explain the ward"]
SECRET = "Mira distrusts the captain."


def _direct(**arguments):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": arguments}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _has(call):
    out = []
    for i, message in enumerate(call["messages"]):
        content = message["content"]
        text = content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)
        if SECRET in text:
            out.append(i)
    return out


@pytest.mark.parametrize("individual", [1, 0])
async def test_group_exchange(client, db, llm_mock, individual):
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    cards = [await client.create("/api/characters", json={"name": name, "description": f"{name} private"}) for name in ("Aria", "Kael")]
    conv = await client.post_json("/api/conversations", json={"kind": "group", "title": "Campfire", "members": [{"character_card_id": card} for card in cards]})
    cid = conv["id"]
    await update_settings({"director_individual_speakers": individual, "enable_agent": 1, "enabled_tools": {"direct_scene": True}})
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Unresolved plot threads.",
        "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"})
    assert made.status_code == 200, made.text

    def queue():
        if individual:
            llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
            for text in ("I found tracks.", "The ward is broken."):
                llm_mock.enqueue_director(_direct(moods=[]))
                llm_mock.enqueue_writer(text)
        else:
            llm_mock.enqueue_director(_direct(moods=[], speaking_plan=_PLAN))
            llm_mock.enqueue_writer("I found tracks.")
            llm_mock.enqueue_writer("The ward is broken.")
        llm_mock.enqueue_state(_state_call())

    queue()
    first = await client.post_checked(f"/api/conversations/{cid}/send", json={"content": "What happened?"})
    assert "event: done" in first.text
    url = f"/api/conversations/{cid}/state"
    for text in ("The key is missing.", SECRET):
        answer = await client.post(url, json={"fragment_id": "threads", "op": "add", "text": text})
        assert answer.status_code == 200, answer.text
    path = await get_messages(cid)
    entries = (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("threads")
    assert (await client.post(url, json={"fragment_id": "threads", "op": "hide_director", "entry_id": entries[1].entry_id})).status_code == 200
    seen = len(llm_mock.captured)
    queue()
    second = await client.post_checked(f"/api/conversations/{cid}/send", json={"content": "And then?"})
    assert "event: done" in second.text
    for call in llm_mock.captured[seen:]:
        print(f"GROUP individual={individual} pass={call['pass']} messages={len(call['messages'])} hidden entry in messages {_has(call)}")
    writers = [c for c in llm_mock.captured[seen:] if c["pass"] == "writer"]
    others = [c for c in llm_mock.captured[seen:] if c["pass"] != "writer"]
    assert writers and all(_has(c) for c in writers), "every Writer request should carry the entry"
    assert not any(_has(c) for c in others), "no Agent request should carry it"
