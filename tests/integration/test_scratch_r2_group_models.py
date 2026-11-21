"""Round 2 re-check: a fragment's own profile in a group exchange (shared Director and individual speakers)."""

import pytest

from backend.database import update_settings

_PLAN = ["aria - Notice the trail", "kael - Explain the ward"]


def _direct(**arguments):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": arguments}}]


def _last(call):
    content = call["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


@pytest.mark.parametrize("individual", [1, 0])
async def test_group_profile_calls(client, db, llm_mock, individual):
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    cards = [await client.create("/api/characters", json={"name": name, "description": f"{name} private"}) for name in ("Aria", "Kael")]
    conv = await client.post_json("/api/conversations", json={"kind": "group", "title": "Campfire", "members": [{"character_card_id": card} for card in cards]})
    await update_settings({"director_individual_speakers": individual, "director_individual_fragments": 1, "enable_agent": 1, "enabled_tools": {"direct_scene": True}})
    endpoint = (await client.post("/api/endpoints", json={"url": "http://tools.local/v1", "api_key": ""})).json()
    await client.put(f"/api/models/{endpoint['agent_active_model_config_id']}", json={"model_name": "tool-model"})
    made = await client.post("/api/interactive-fragments", json={
        "id": "omen", "label": "Omen", "field_type": "string", "description": "The omen.", "injection_label": "Omen", "profile_endpoint_id": endpoint["id"]})
    assert made.status_code == 200, made.text
    for _ in range(8):
        llm_mock.enqueue_director(_direct(speaking_plan=_PLAN, moods=[]))
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_writer("The ward is broken.")
    answer = await client.post_checked(f"/api/conversations/{conv['id']}/send", json={"content": "What happened?"})
    assert "event: done" in answer.text
    seen = []
    for call in llm_mock.captured:
        if call["pass"] != "director":
            continue
        text = _last(call)
        target = "omen" if "The omen." in text else ("plan" if "speaking_plan" in text and "Fill ONLY" in text else "moods or other")
        seen.append((target, call.get("endpoint"), call.get("model")))
    for item in seen:
        print(f"GMODELS individual={individual}:", item)
    assert any(t == "omen" and e == "http://tools.local/v1" and m == "tool-model" for t, e, m in seen)
    assert all(e != "http://tools.local/v1" for t, e, m in seen if t != "omen")
