"""A fragment's own profile: server, model and samplers of that profile reach its call, whether or not the Agent lane has its own server."""

import pytest

import backend.database as dbmod
from backend.pipeline import handle_turn


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _last_text(call):
    content = call["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


async def _endpoint(client, url, role, model, temperature):
    endpoint = await client.post("/api/endpoints", json={"url": url, "api_key": ""})
    assert endpoint.status_code == 200, endpoint.text
    eid = endpoint.json()["id"]
    config = await client.post(f"/api/endpoints/{eid}/models", json={"role": role, "model_name": model, "temperature": temperature, "top_k": None})
    assert config.status_code == 200, config.text
    field = "agent_active_model_config_id" if role == "agent" else "active_model_config_id"
    assert (await client.put(f"/api/endpoints/{eid}", json={field: config.json()["id"]})).status_code == 200
    return eid


@pytest.mark.parametrize("separate_agent", [False, True])
async def test_profile_samplers_reach_the_call(client, db, llm_mock, separate_agent):
    cid = f"conv-params-{separate_agent}"
    await dbmod.create_conversation(cid, "params", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    settings = {"enable_agent": True, "enabled_tools": {"direct_scene": True}, "director_individual_fragments": 1}
    if separate_agent:
        agent = await _endpoint(client, "http://agent.local/v1", "agent", "agent-model", 0.55)
        settings.update({"agent_same_as_writer": False, "agent_endpoint_id": agent})
    assert (await client.put("/api/settings", json=settings)).status_code == 200
    tools = await _endpoint(client, "http://tools.local/v1", "agent", "tool-model", 0.1)
    for row in (
        {"id": "omen", "label": "Omen", "field_type": "string", "profile_endpoint_id": tools},
        {"id": "weather", "label": "Weather", "field_type": "string"},
    ):
        made = await client.post("/api/interactive-fragments", json={"description": f"The {row['id']}.", "injection_label": row["label"], **row})
        assert made.status_code == 200, made.text
    for _ in range(4):
        llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She walks on.")
    events = [ev async for ev in handle_turn(cid, "hello")]
    assert not [e for e in events if e.get("event") == "error"], events
    seen = {}
    for call in llm_mock.captured:
        if call["pass"] != "director":
            continue
        text = _last_text(call)
        target = "omen" if "The omen." in text else "weather" if "The weather." in text else "moods"
        seen[target] = (call.get("endpoint"), call.get("model"), call["params"].get("temperature"), "top_k" in call["params"])
        print(f"PARAMS separate_agent={separate_agent} {target}: {seen[target]}")
    assert seen["omen"] == ("http://tools.local/v1", "tool-model", 0.1, False)
    assert seen["weather"][0] != "http://tools.local/v1" and seen["weather"][2] != 0.1
    assert seen["moods"][0] != "http://tools.local/v1" and seen["moods"][2] != 0.1
    if separate_agent:
        assert seen["weather"][:3] == ("http://agent.local/v1", "agent-model", 0.55)
