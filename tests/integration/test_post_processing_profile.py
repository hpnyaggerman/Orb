"""A post-processing fragment's edit call runs on the profile the fragment names."""

import pytest

import backend.database as dbmod
from backend.pipeline import handle_turn

_POLISH = "Polish the greeting."
_TRIM = "Trim the greeting."


def _edit(find, replace):
    call = {"name": "editor_find_replace", "arguments": {"patches": [{"find": find, "replace": replace}]}}
    return [{"type": "function", "function": call}]


def _text(call):
    content = call["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


async def _profile(client, url, model=None):
    """A chat endpoint used as a profile, with Agent settings of *model* at temperature 0.1, or none."""
    endpoint = await client.post_json("/api/endpoints", json={"url": url, "api_key": ""})
    if model:
        config = await client.post_json(
            f"/api/endpoints/{endpoint['id']}/models", json={"role": "agent", "model_name": model, "temperature": 0.1}
        )
        await client.put_checked(f"/api/endpoints/{endpoint['id']}", json={"agent_active_model_config_id": config["id"]})
    else:
        await client.put_checked(f"/api/endpoints/{endpoint['id']}", json={"agent_active_model_config_id": None})
    return endpoint["id"]


async def _chat(client, cid, *, per_fragment, polish_profile, trim_profile=None):
    await dbmod.create_conversation(cid, "edits", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in await client.get_json("/api/interactive-fragments"):
        await client.put_checked(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put_checked(
        "/api/settings", json={"enable_agent": True, "enabled_tools": {}, "director_individual_fragments": per_fragment}
    )
    for fid, description, order, profile in (("polish", _POLISH, 1, polish_profile), ("trim", _TRIM, 2, trim_profile)):
        row = {"id": fid, "label": fid.title(), "injection_label": fid.title(), "description": description}
        made = await client.post_json(
            "/api/interactive-fragments",
            json={**row, "field_type": "post_processing", "sort_order": order, "profile_endpoint_id": profile},
        )
        assert made["profile_endpoint_id"] == profile


def _edit_calls(llm_mock):
    """Each edit call by the fragment it was made for: its server, model and temperature."""
    seen = {}
    for call in llm_mock.captured:
        if call["pass"] == "post_processing":
            target = "polish" if _POLISH in _text(call) else "trim" if _TRIM in _text(call) else "?"
            seen[target] = (call["endpoint"], call["model"], call["params"].get("temperature"))
    return seen


@pytest.mark.parametrize("per_fragment", [0, 1])
async def test_the_fragments_edit_call_runs_on_its_profile_in_either_director_mode(client, llm_mock, per_fragment):
    edits = await _profile(client, "http://edits.local/v1", "edit-model")
    cid = f"conv-pp-profile-{per_fragment}"
    await _chat(client, cid, per_fragment=per_fragment, polish_profile=edits)
    llm_mock.enqueue_writer("Hello there.")
    llm_mock.enqueue_post_processing(_edit("Hello", "Hey"))
    llm_mock.enqueue_post_processing(_edit("Hey there.", "Hey."))
    events = [event async for event in handle_turn(cid, "hi")]
    assert not [event for event in events if event.get("event") in ("error", "warning")], events
    seen = _edit_calls(llm_mock)
    assert seen["polish"] == ("http://edits.local/v1", "edit-model", 0.1)
    # The fragment without a profile stays on the Agent lane.
    assert seen["trim"][:2] != ("http://edits.local/v1", "edit-model")
    reply = [message for message in await dbmod.get_messages(cid) if message["role"] == "assistant"][-1]
    assert reply["content"] == "Hey."


async def test_a_profile_without_agent_settings_leaves_the_call_on_the_agent_lane(client, llm_mock):
    empty = await _profile(client, "http://empty.local/v1")
    await _chat(client, "conv-pp-empty", per_fragment=0, polish_profile=empty)
    llm_mock.enqueue_writer("Hello there.")
    await _drain(handle_turn("conv-pp-empty", "hi"))
    assert _edit_calls(llm_mock)["polish"][0] != "http://empty.local/v1"


async def test_a_failed_call_on_the_profile_skips_that_fragment_only(client, llm_mock):
    edits = await _profile(client, "http://edits.local/v1", "edit-model")
    await _chat(client, "conv-pp-fail", per_fragment=0, polish_profile=edits)
    llm_mock.enqueue_writer("Hello there.")
    llm_mock.fail("post_processing", RuntimeError("connection dropped"))
    llm_mock.enqueue_post_processing(_edit("there", "friend"))
    events = await _drain(handle_turn("conv-pp-fail", "hi"))
    warnings = [event["data"]["headline"] for event in events if event.get("event") == "warning"]
    assert len(warnings) == 1 and "Polish" in warnings[0] and "didn't finish" in warnings[0]
    assert _edit_calls(llm_mock)["polish"][0] == "http://edits.local/v1"
    reply = [message for message in await dbmod.get_messages("conv-pp-fail") if message["role"] == "assistant"][-1]
    assert reply["content"] == "Hello friend."


async def test_the_profile_stays_with_the_type_and_leaves_with_it(client):
    edits = await _profile(client, "http://edits.local/v1", "edit-model")
    made = await client.post_json(
        "/api/interactive-fragments",
        json={
            "id": "polish",
            "label": "Polish",
            "injection_label": "Polish",
            "description": _POLISH,
            "field_type": "post_processing",
            "profile_endpoint_id": edits,
        },
    )
    assert made["profile_endpoint_id"] == edits
    assert (await client.put_json("/api/interactive-fragments/polish", json={"post_processing_gate": "Is it long?"}))[
        "profile_endpoint_id"
    ] == edits
    assert (await client.put_json("/api/interactive-fragments/polish", json={"field_type": "feedback"}))[
        "profile_endpoint_id"
    ] is None


async def _drain(events):
    return [event async for event in events]
