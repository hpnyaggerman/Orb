"""Scratch checks designed around three fixes to group individual speaker mode.

With the switch on, an exchange opens once (lorebook pick, speaking plan) and every speaker runs its own Director. The checks:
the opening's recorded calls, timing and reasoning are saved with every reply; the planning call is made only when the
Director chooses the speakers; the second speaker starts from the state and moods the first speaker's reply left.
"""

import json

import backend.database as dbmod
from backend.database import create_lorebook_entry, create_world, get_messages, update_settings

_PLAN = ["aria - Notice the trail", "kael - Explain the ward"]


def _direct(**arguments):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": arguments}}]


def _pick(*names):
    call = {"name": "select_lorebook", "arguments": {"selected_lorebook_entries": list(names)}}
    return {"tool_calls": [{"type": "function", "function": call}]}


def _directors(llm_mock):
    out = []
    for call in llm_mock.captured:
        if call["pass"] == "director":
            content = call["messages"][-1]["content"]
            out.append(content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content))
    return out


async def _group(client, **fields):
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    cards = [await client.create("/api/characters", json={"name": name, "description": f"{name} private"}) for name in ("Aria", "Kael")]
    body = {"kind": "group", "title": "Campfire", **fields, "members": [{"character_card_id": card} for card in cards]}
    conv = await client.post_json("/api/conversations", json=body)
    members = await client.get_json(f"/api/conversations/{conv['id']}/members")
    await update_settings({"director_individual_speakers": 1, "enable_agent": 1, "enabled_tools": {"direct_scene": True}})
    return conv, members


async def _send(client, cid, content, **extra):
    response = await client.post_checked(f"/api/conversations/{cid}/send", json={"content": content, **extra})
    assert "event: done" in response.text
    return response


async def test_the_openings_record_is_saved_with_every_reply(client, db, llm_mock):
    world = await create_world({"name": "World", "is_global": True})
    await create_lorebook_entry(world["id"], {"name": "Dragon", "content": "The dragon guards a hidden hoard."})
    conv, _ = await _group(client)
    await update_settings({"agentic_lorebook_enabled": 1})
    llm_mock.enqueue_workflow(_pick("Dragon"))
    llm_mock.enqueue_reasoning("director", "Aria first, then Kael.")
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    llm_mock.enqueue_director(_direct(moods=["tense"]))
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, conv["id"], "What happened?")
    replies = [m for m in await get_messages(conv["id"]) if m["role"] == "assistant"]
    assert len(replies) == 2
    for reply in replies:
        row = await db.one(
            "SELECT tool_calls, latency_breakdown, reasoning_director FROM conversation_logs WHERE message_id = ?", (reply["id"],)
        )
        calls = json.loads(row["tool_calls"])
        assert [call["name"] for call in calls] == ["select_lorebook", "direct_scene", "direct_scene"]
        assert calls[1]["arguments"] == {"speaking_plan": _PLAN}
        assert (row["reasoning_director"] or "").startswith("Aria first, then Kael.")
        assert "Speaking plan" in (row["latency_breakdown"] or "")
    # One pick for the exchange, and every speaker writes with the lore it selected.
    picks = [c for c in llm_mock.captured if c["pass"] == "workflow"]
    assert len(picks) == 1
    writers = [json.dumps(c["messages"]) for c in llm_mock.captured if c["pass"] == "writer"]
    assert len(writers) == 2 and all("hidden hoard" in text for text in writers)


async def test_a_director_chosen_exchange_makes_one_planning_call(client, db, llm_mock):
    conv, _ = await _group(client)
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, conv["id"], "What happened?")
    requests = _directors(llm_mock)
    assert len(requests) == 3
    assert "Fill ONLY the 'speaking_plan' parameter." in requests[0] and "Valid unmuted speaker keys: aria, kael" in requests[0]
    for own in requests[1:]:
        assert "Valid unmuted speaker keys" not in own
        unavailable = next(ln for ln in own.split("\n") if ln.startswith("Interactive fields unavailable this turn"))
        assert "speaking_plan" in unavailable


async def test_a_pinned_speaker_costs_no_planning_call(client, db, llm_mock):
    conv, members = await _group(client)
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("Kael speaks.")
    await _send(client, conv["id"], "Kael?", speaker_member_id=members[1]["id"])
    requests = _directors(llm_mock)
    assert len(requests) == 1 and "Fill ONLY the 'speaking_plan' parameter." not in requests[0]
    assert [m["content"] for m in await get_messages(conv["id"]) if m["role"] == "assistant"] == ["Kael speaks."]


async def test_a_round_robin_speaker_costs_no_planning_call(client, db, llm_mock):
    conv, _ = await _group(client, group_turn_mode="round_robin")
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("My turn.")
    await _send(client, conv["id"], "Go on.")
    requests = _directors(llm_mock)
    assert len(requests) == 1 and "Fill ONLY the 'speaking_plan' parameter." not in requests[0]
    assert [m["content"] for m in await get_messages(conv["id"]) if m["role"] == "assistant"] == ["My turn."]


async def test_the_second_speaker_starts_from_what_the_first_reply_left(client, db, llm_mock):
    conv, members = await _group(client)
    cid = conv["id"]
    payload = {"id": "place", "label": "Place", "description": "Where the scene is.", "field_type": "state", "state_mode": "value",
               "state_update": "before_writer", "state_inject": "both", "injection_label": "Place"}
    assert (await client.post("/api/interactive-fragments", json=payload)).status_code == 200
    opening, _ = await dbmod.add_message(cid, "assistant", "The fire crackles.", 0, speaker_member_id=members[0]["id"])
    await dbmod.set_active_leaf(cid, opening)
    put = await client.post(f"/api/conversations/{cid}/state", json={"fragment_id": "place", "op": "set", "text": "Harbor"})
    assert put.status_code == 200, put.text
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    llm_mock.enqueue_director(_direct(moods=["tense"], place="Docks"))
    llm_mock.enqueue_writer("We reach the quay.")
    llm_mock.enqueue_director(_direct(moods=["tense"]))
    llm_mock.enqueue_writer("The water is black.")
    await _send(client, cid, "Where to?")
    _, first, second = _directors(llm_mock)
    assert "* place: Harbor" in first
    assert "* place: Docks" in second, [ln for ln in second.split("\n") if "place" in ln or "Saved state" in ln]
    assert "Previously active moods: tense" in second
    writers = [json.dumps(c["messages"][-1]) for c in llm_mock.captured if c["pass"] == "writer"]
    assert "Docks" in writers[1]
    replies = [m for m in await get_messages(cid) if m["role"] == "assistant"][-2:]
    changes = [[(e["fragment_id"], e["text"]) for e in await dbmod.get_state_events_for_message(m["id"])] for m in replies]
    assert changes == [[("place", "Docks")], []]
    view = await dbmod.fold_path_state(cid, [m["id"] for m in await get_messages(cid)])
    assert [entry.text for entry in view.active("place")] == ["Docks"]


async def test_the_carried_state_equals_the_stored_state(client, db, llm_mock, monkeypatch):
    import backend.pipeline.entrypoints as entrypoints

    carried = []
    advance = entrypoints._advance_baseline

    def spy(director, *args):
        advance(director, *args)
        carried.append(director["fragment_state"].copy())

    monkeypatch.setattr(entrypoints, "_advance_baseline", spy)
    conv, members = await _group(client)
    cid = conv["id"]
    for fid, mode, update in (("place", "value", "before_writer"), ("threads", "entries", "manual")):
        payload = {"id": fid, "label": fid.title(), "description": "d", "field_type": "state", "state_mode": mode,
                   "state_update": update, "state_inject": "both", "injection_label": fid.title()}
        assert (await client.post("/api/interactive-fragments", json=payload)).status_code == 200
    opening, _ = await dbmod.add_message(cid, "assistant", "The fire crackles.", 0, speaker_member_id=members[0]["id"])
    await dbmod.set_active_leaf(cid, opening)
    for body in ({"fragment_id": "place", "op": "set", "text": "Harbor"}, {"fragment_id": "threads", "op": "add", "text": "The key."}):
        assert (await client.post(f"/api/conversations/{cid}/state", json=body)).status_code == 200
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    llm_mock.enqueue_director(_direct(moods=[], place="Docks"))
    llm_mock.enqueue_writer("We reach the quay.")
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("The water is black.")
    await _send(client, cid, "Where to?")
    path = [m["id"] for m in await get_messages(cid)]
    replies = [m["id"] for m in await get_messages(cid) if m["role"] == "assistant"][-2:]
    stored = await dbmod.fold_path_state(cid, path[: path.index(replies[0]) + 1])

    def shape(view):
        return {
            fid: [(e.entry_id, e.text, e.hidden_director, e.hidden_writer, e.protected, e.message_id, e.first_turn) for e in view.active(fid)]
            for fid in sorted(view.entries)
        }

    assert len(carried) == 2
    assert shape(carried[0]) == shape(stored)


async def test_individual_speakers_with_one_call_per_fragment(client, db, llm_mock):
    conv, _ = await _group(client)
    await update_settings({"director_individual_fragments": 1})
    payload = {"id": "Stage-Note", "label": "Weather", "description": "What the weather is.", "field_type": "string",
               "injection_label": "Weather"}
    assert (await client.post("/api/interactive-fragments", json=payload)).status_code == 200
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    for weather in ("Rain.", "Fog."):
        llm_mock.enqueue_director(_direct(stage_note=weather))
        llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, conv["id"], "What happened?")
    requests = _directors(llm_mock)
    targets = [text.split("Fill ONLY", 1)[1].split("\n", 1)[0].strip() for text in requests]
    assert targets == [
        "the 'speaking_plan' parameter. Leave moods and all other fields empty.",
        "the 'stage_note' parameter. Leave moods and all other fields empty.",
        ": moods.",
        "the 'stage_note' parameter. Leave moods and all other fields empty.",
        ": moods.",
    ]
    writers = [json.dumps(c["messages"][-1]) for c in llm_mock.captured if c["pass"] == "writer"]
    assert "Rain." in writers[0] and "Fog." in writers[1] and "Rain." not in writers[1]

