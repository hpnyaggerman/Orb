"""Round 2, T2: a fragment that names a profile runs its own call on that profile's Agent model; everything else stays put."""

import pytest

import backend.database as dbmod
from backend.database.connection import get_db
from backend.pipeline import handle_turn


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _last_text(call):
    content = call["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


async def _profile(client, url, model=None):
    endpoint = await client.post("/api/endpoints", json={"url": url, "api_key": ""})
    assert endpoint.status_code == 200, endpoint.text
    eid = endpoint.json()["id"]
    if model:
        config = await client.post(f"/api/endpoints/{eid}/models", json={"role": "agent", "model_name": model, "temperature": 0.1})
        assert config.status_code == 200, config.text
        pointed = await client.put(f"/api/endpoints/{eid}", json={"agent_active_model_config_id": config.json()["id"]})
        assert pointed.status_code == 200, pointed.text
    return eid


@pytest.mark.parametrize("per_fragment", [1, 0])
async def test_which_server_each_call_uses(client, db, llm_mock, per_fragment):
    cid = f"conv-models-{per_fragment}"
    await dbmod.create_conversation(cid, "models", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True},
                                            "director_individual_fragments": per_fragment})
    tools = await _profile(client, "http://tools.local/v1", "tool-model")
    # A profile of an upgraded database that was never used for the Agent lane: its Agent pointer is empty.
    empty = await _profile(client, "http://empty.local/v1")
    async with get_db() as conn:
        await conn.execute("UPDATE endpoints SET agent_active_model_config_id = NULL WHERE id = ?", (empty,))
        await conn.commit()
    rows = [
        {"id": "omen", "label": "Omen", "field_type": "string", "profile_endpoint_id": tools},
        {"id": "weather", "label": "Weather", "field_type": "string"},
        {"id": "place", "label": "Place", "field_type": "state", "state_mode": "value", "state_update": "before_writer", "profile_endpoint_id": empty},
        {"id": "threads", "label": "Threads", "field_type": "state", "state_mode": "entries", "state_update": "after_reply", "profile_endpoint_id": tools},
        {"id": "clues", "label": "Clues", "field_type": "state", "state_mode": "entries", "state_update": "after_reply"},
    ]
    for row in rows:
        made = await client.post("/api/interactive-fragments", json={"description": f"The {row['id']}.", "injection_label": row["label"], **row})
        assert made.status_code == 200, made.text
    for _ in range(6):
        llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She walks on.")
    for _ in range(3):
        llm_mock.enqueue_state(_state_call())
    events = [ev async for ev in handle_turn(cid, "hello")]
    assert not [e for e in events if e.get("event") == "error"], events
    seen = []
    for call in llm_mock.captured:
        if call["pass"] not in ("director", "state"):
            continue
        text = _last_text(call)
        target = next((row["id"] for row in rows if f"The {row['id']}." in text), "moods or combined")
        if call["pass"] == "director" and sum(f"The {row['id']}." in text for row in rows) > 1:
            target = "combined"
        if call["pass"] == "state" and sum(f"The {row['id']}." in text for row in rows) > 1:
            target = "combined"
        seen.append((call["pass"], target, call.get("endpoint"), call.get("model")))
    for item in seen:
        print(f"MODELS per_fragment={per_fragment}:", item)
    by = {(p, t): (e, m) for p, t, e, m in seen}
    if per_fragment:
        assert by[("director", "omen")] == ("http://tools.local/v1", "tool-model")
        assert by[("state", "threads")] == ("http://tools.local/v1", "tool-model")
        assert by[("director", "weather")][0] != "http://tools.local/v1"
        assert by[("director", "place")][0] not in ("http://tools.local/v1", "http://empty.local/v1")
        assert by[("state", "clues")][0] != "http://tools.local/v1"
    else:
        assert all(e not in ("http://tools.local/v1", "http://empty.local/v1") for _, _, e, _ in seen)
