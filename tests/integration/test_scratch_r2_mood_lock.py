"""A mood that shares its id with a value the Agent may not change stays offered to the Director."""

import pytest

import backend.database as dbmod
from backend.pipeline import handle_turn


def _text(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append(content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content))
    return "\n".join(out)


@pytest.mark.parametrize("per_fragment", [0, 1])
@pytest.mark.parametrize("lock", ["none", "protect", "hide_director"])
async def test_mood_sharing_an_id_with_a_locked_value(client, db, llm_mock, per_fragment, lock):
    cid = f"conv-moodx-{per_fragment}-{lock}"
    await dbmod.create_conversation(cid, "moodx", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    for row in (await client.get("/api/fragments")).json():
        await client.put(f"/api/fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True},
                                            "director_individual_fragments": per_fragment})
    mood = await client.post("/api/fragments", json={"id": "tension", "label": "Tension", "description": "A tense scene.",
                                                     "prompt_text": "Write tensely.", "negative_prompt": ""})
    assert mood.status_code == 200, mood.text
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "tension", "label": "Tension level", "description": "How tense it is.",
        "injection_label": "Tension level", "state_mode": "value", "state_update": "before_writer"})
    assert made.status_code == 200, made.text
    url = f"/api/conversations/{cid}/state"
    assert (await client.post(url, json={"fragment_id": "tension", "op": "set", "text": "High"})).status_code == 200
    if lock != "none":
        path = await dbmod.get_messages(cid)
        entry = (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("tension")[0]
        assert (await client.post(url, json={"fragment_id": "tension", "op": lock, "entry_id": entry.entry_id})).status_code == 200
    for _ in range(3):
        llm_mock.enqueue_director([{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": ["tension"]}}}])
    llm_mock.enqueue_writer("She walks on.")
    events = [ev async for ev in handle_turn(cid, "hello")]
    offered = []
    for call in [c for c in llm_mock.captured if c["pass"] == "director"]:
        text = _text(call)
        if "Available writing moods:" in text:
            offered.append("* [tension]" in text.split("Available writing moods:")[1])
    done = next((e["data"] for e in events if e.get("event") == "director_done"), {})

    assert offered and all(offered), offered
    assert done.get("active_moods") == ["tension"]
