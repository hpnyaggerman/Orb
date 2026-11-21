"""Fragment Descriptions name whoever a Director run directs, in the request text and in the per-call output constraint."""

import json

import backend.database as dbmod
from backend.database import update_settings
from backend.pipeline import handle_turn

_PLAN = ["aria - Notice the trail", "kael - Explain the ward"]
_FRAGMENTS = [
    {"field_type": "string", "id": "next_move", "label": "Next move", "description": "What {{char}} does next. {{random::a::b}}",
     "injection_label": "Next move"},
    {"field_type": "state", "state_inject": "both", "id": "carried", "label": "Carried", "description": "What {{char}} is carrying.",
     "injection_label": "Carried", "state_mode": "entries", "state_update": "before_writer"},
]
_MOOD = {"id": "calm", "label": "Calm", "description": "When {{char}} is calm.", "prompt_text": "Write calmly."}


def _direct(**arguments):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": arguments}}]


def _state():
    return [{"type": "function", "function": {"name": "update_state", "arguments": {}}}]


def _text(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append(content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content))
    return "\n".join(out)


def _constraint(call):
    return json.dumps(call["params"].get("json_schema"))


async def _fragments(client):
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    for row in (await client.get("/api/fragments")).json():
        await client.put(f"/api/fragments/{row['id']}", json={"enabled": False})
    for body in _FRAGMENTS:
        assert (await client.post("/api/interactive-fragments", json=body)).status_code == 200
    assert (await client.post("/api/fragments", json=_MOOD)).status_code == 200


async def test_a_solo_chat_names_its_character_in_the_request_and_in_the_constraint(client, db, llm_mock):
    card = await client.post_json("/api/characters", json={"name": "Ana"})
    cid = "conv-desc-solo"
    await dbmod.create_conversation(cid, "desc", "Ana", "a scenario", character_card_id=card["id"])
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    await _fragments(client)
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    llm_mock.enqueue_director(_direct(moods=[], next_move="Waits."))
    llm_mock.enqueue_state(_state())
    llm_mock.enqueue_writer("She waits.")
    _ = [ev async for ev in handle_turn(cid, "hello")]
    director = next(c for c in llm_mock.captured if c["pass"] == "director")
    state = next(c for c in llm_mock.captured if c["pass"] == "state")

    # Names are filled; an inline macro in a Description is left as written, as it is today.
    assert "* next_move (single value): What Ana does next. {{random::a::b}}" in _text(director)
    assert "* [calm] - When Ana is calm." in _text(director)
    assert "What Ana does next." in _constraint(director) and "{{char}}" not in _constraint(director)
    assert "What to record: What Ana is carrying." in _text(state)
    assert "What Ana is carrying." in _constraint(state) and "{{char}}" not in _constraint(state)
    # The cached tool definitions carry no Description at all.
    for call in (director, state):
        assert "does next" not in json.dumps(call["tools"]) and "carrying" not in json.dumps(call["tools"])


async def _group(client, individual):
    await _fragments(client)
    cards = [await client.create("/api/characters", json={"name": name, "description": f"{name} private"}) for name in ("Aria", "Kael")]
    body = {"kind": "group", "title": "The Crew", "members": [{"character_card_id": card} for card in cards]}
    conv = await client.post_json("/api/conversations", json=body)
    await update_settings({"director_individual_speakers": individual, "enable_agent": 1, "enabled_tools": {"direct_scene": True}})
    return conv["id"]


async def _send(client, cid):
    response = await client.post_checked(f"/api/conversations/{cid}/send", json={"content": "What happened?"})
    assert "event: done" in response.text


async def test_a_shared_run_in_a_group_names_the_group(client, db, llm_mock):
    cid = await _group(client, 0)
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN, moods=[]))
    llm_mock.enqueue_state(_state())
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, cid)
    director = [c for c in llm_mock.captured if c["pass"] == "director"]
    state = [c for c in llm_mock.captured if c["pass"] == "state"]

    assert len(director) == 1 and len(state) == 1
    assert "What The Crew does next." in _text(director[0]) and "What The Crew does next." in _constraint(director[0])
    assert "What to record: What The Crew is carrying." in _text(state[0]) and "The Crew is carrying" in _constraint(state[0])


async def test_each_speakers_own_run_names_that_speaker(client, db, llm_mock):
    cid = await _group(client, 1)
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    for _ in range(2):
        llm_mock.enqueue_director(_direct(moods=[]))
        llm_mock.enqueue_state(_state())
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, cid)
    _, aria, kael = [c for c in llm_mock.captured if c["pass"] == "director"]
    aria_state, kael_state = [c for c in llm_mock.captured if c["pass"] == "state"]

    for call, state, name, other in ((aria, aria_state, "Aria", "Kael"), (kael, kael_state, "Kael", "Aria")):
        assert f"What {name} does next." in _text(call) and f"When {name} is calm." in _text(call)
        assert f"What {name} does next." in _constraint(call)
        assert f"What to record: What {name} is carrying." in _text(state) and f"What {name} is carrying." in _constraint(state)
        for text in (_text(call).split("What happened?")[-1], _constraint(call), _constraint(state)):
            assert f"What {other} " not in text and "The Crew does" not in text and "{{char}}" not in text
    # One cached tool definition for every speaker.
    assert json.dumps(aria["tools"]) == json.dumps(kael["tools"])
    assert json.dumps(aria_state["tools"]) == json.dumps(kael_state["tools"])
