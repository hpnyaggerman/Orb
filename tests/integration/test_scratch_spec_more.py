"""Spec scenarios no other check on this tree exercises: ids in the feedback call, an exact key beside a variant, a mood that
was not offered, a failing profile, group exchanges, and state entries at the cap, across branches and after an unretire."""

import json

import backend.database as dbmod
from backend.database import update_settings
from backend.pipeline import handle_turn


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": args}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _text(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append(content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content))
    return "\n".join(out)


async def _start(client, cid, **settings):
    await dbmod.create_conversation(cid, "spec", "Bot", "a scenario")
    leaf, _ = await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    for row in (await client.get("/api/fragments")).json():
        await client.put(f"/api/fragments/{row['id']}", json={"enabled": False})
    assert (await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}, **settings})).status_code == 200
    return leaf


async def _fragment(client, fid, label, field_type="string", **extra):
    body = {"id": fid, "label": label, "description": f"What the {label.lower()} is.", "field_type": field_type, "injection_label": label, **extra}
    made = await client.post("/api/interactive-fragments", json=body)
    assert made.status_code == 200, made.text


async def _turn(cid, text="hello"):
    events = [event async for event in handle_turn(cid, text)]
    return next((event["data"] for event in events if event.get("event") == "director_done"), {}), events


# -- fragment ids ----------------------------------------------------------------------------------------------------------


async def test_feedback_ids_are_shown_in_wire_form_and_a_variant_key_is_recorded(client, db, llm_mock):
    await _start(client, "conv-fb")
    await _fragment(client, "Tone-Check", "Tone", "feedback")
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("She walks on.")
    llm_mock.enqueue_feedback([{"type": "function", "function": {"name": "give_feedback", "arguments": {"toneCheck": "Too fast."}}}])
    _, events = await _turn("conv-fb")
    call = next(c for c in llm_mock.captured if c["pass"] == "feedback")
    request, constraint = _text(call).split("She walks on.")[-1], json.dumps(call["params"].get("json_schema"))
    assert "tone_check" in request and "Tone-Check" not in request
    assert '"tone_check"' in constraint and "Tone-Check" not in constraint and "Tone-Check" not in json.dumps(call["tools"])
    values = next(event["data"]["values"] for event in events if event.get("event") == "feedback")
    assert values == {"Tone-Check": "Too fast."}


async def test_the_exact_spelling_wins_and_the_output_constraint_names_the_wire_form(client, db, llm_mock):
    await _start(client, "conv-exact")
    await _fragment(client, "plot-twist", "Surprise")
    await _fragment(client, "Stage-Note", "Weather")
    llm_mock.enqueue_director(_direct(**{"moods": [], "plot-twist": "A stranger arrives.", "plot_twist": "ignored", "stage_note": "Rain."}))
    llm_mock.enqueue_writer("She walks on.")
    done, _ = await _turn("conv-exact")
    assert done["extra_fields"] == {"plot-twist": "A stranger arrives.", "Stage-Note": "Rain."}
    call = next(c for c in llm_mock.captured if c["pass"] == "director")
    assert {"plot_twist", "stage_note"} <= set(call["params"]["json_schema"]["properties"])
    assert not {"plot-twist", "Stage-Note"} & set(call["params"]["json_schema"]["properties"])


async def test_a_mood_that_was_not_offered_is_dropped(client, db, llm_mock):
    await _start(client, "conv-mood")
    mood = {"id": "slow-burn", "label": "Slow burn", "description": "A patient scene.", "prompt_text": "Write slowly."}
    assert (await client.post("/api/fragments", json=mood)).status_code == 200
    llm_mock.enqueue_director(_direct(moods=["giddy", "slow_burn"]))
    llm_mock.enqueue_writer("She waits.")
    done, _ = await _turn("conv-mood")
    assert done["active_moods"] == ["slow-burn"]


# -- a fragment's own profile ------------------------------------------------------------------------------------------------


async def test_a_failing_call_on_a_profile_skips_that_fragment_only(client, db, llm_mock):
    await _start(client, "conv-profile-down", director_individual_fragments=True)
    endpoint = (await client.post("/api/endpoints", json={"url": "http://tools.local/v1", "api_key": ""})).json()["id"]
    config = (await client.post(f"/api/endpoints/{endpoint}/models", json={"role": "agent", "model_name": "tool-model"})).json()["id"]
    assert (await client.put(f"/api/endpoints/{endpoint}", json={"agent_active_model_config_id": config})).status_code == 200
    await _fragment(client, "omen", "Omen", profile_endpoint_id=endpoint)
    await _fragment(client, "weather", "Weather")
    kept = await client.put("/api/interactive-fragments/omen", json={"label": "Omen sign"})
    assert kept.json()["profile_endpoint_id"] == endpoint
    # The fragment's own call, the first Director call of the turn, fails before it is answered.
    llm_mock.fail("director", RuntimeError("profile server unreachable"))
    llm_mock.enqueue_director(_direct(weather="Rain."))
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("She walks on.")
    done, events = await _turn("conv-profile-down")
    director = [c for c in llm_mock.captured if c["pass"] == "director"]
    assert [c["endpoint"] == "http://tools.local/v1" for c in director] == [True, False, False]
    assert "weather" in done["extra_fields"] and "omen" not in done["extra_fields"]
    warnings = [event["data"] for event in events if event.get("event") == "warning"]
    assert len(warnings) == 1 and "profile server unreachable" in json.dumps(warnings[0])
    assert (await dbmod.get_messages("conv-profile-down"))[-1]["content"] == "She walks on."


# -- group exchanges ---------------------------------------------------------------------------------------------------------

_PLAN = ["aria - Notice the trail", "kael - Explain the ward"]


async def _group(client, individual):
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    cards = [await client.create("/api/characters", json={"name": name, "description": f"{name} private"}) for name in ("Aria", "Kael")]
    conv = await client.post_json("/api/conversations", json={"kind": "group", "title": "Campfire", "members": [{"character_card_id": card} for card in cards]})
    await update_settings({"director_individual_speakers": individual, "enable_agent": 1, "enabled_tools": {"direct_scene": True}})
    return conv["id"]


async def _send(client, cid):
    response = await client.post_checked(f"/api/conversations/{cid}/send", json={"content": "What happened?"})
    assert "event: done" in response.text


async def test_a_fragment_that_fired_for_the_first_speaker_rests_for_the_second(client, db, llm_mock):
    cid = await _group(client, 1)
    await _fragment(client, "omen", "Omen", cooldown_turns=1)
    llm_mock.enqueue_director(_direct(speaking_plan=_PLAN))
    llm_mock.enqueue_director(_direct(moods=[], omen="A raven lands."))
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_director(_direct(moods=[], omen="ignored while resting"))
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, cid)
    _, first, second = [_text(c).split("What happened?")[-1] for c in llm_mock.captured if c["pass"] == "director"]

    def unavailable(request):
        return next((line for line in request.split("\n") if line.startswith("Interactive fields unavailable this turn")), "")

    assert "omen" not in unavailable(first) and "omen" in unavailable(second)
    writers = [json.dumps(c["messages"][-1]) for c in llm_mock.captured if c["pass"] == "writer"]
    assert "A raven lands." in writers[0] and "ignored while resting" not in writers[1]


async def test_the_after_reply_state_update_runs_once_after_the_last_speaker(client, db, llm_mock):
    for individual in (1, 0):
        llm_mock.captured.clear()
        cid = await _group(client, individual)
        if individual:
            await _fragment(client, "threads", "Threads", "state", state_mode="entries", state_update="after_reply", state_inject="both")
        else:
            await client.put("/api/interactive-fragments/threads", json={"enabled": True})
        llm_mock.enqueue_director(_direct(speaking_plan=_PLAN, **({} if individual else {"moods": []})))
        for _ in range(2 if individual else 0):
            llm_mock.enqueue_director(_direct(moods=[]))
        llm_mock.enqueue_writer("I found tracks.")
        llm_mock.enqueue_writer("The ward is broken.")
        llm_mock.enqueue_state(_state_call(threads=["The ward is broken."]))
        await _send(client, cid)
        passes = [c["pass"] for c in llm_mock.captured if c["pass"] in ("director", "writer", "state")]
        if individual:
            assert passes == ["director", "director", "writer", "director", "writer", "state"]
        else:
            # One Director run directs the whole exchange.
            assert passes == ["director", "writer", "writer", "state"]


# -- state entries -----------------------------------------------------------------------------------------------------------


async def _list(client, cid, **settings):
    leaf = await _start(client, cid, **settings)
    await _fragment(client, "threads", "Threads", "state", state_mode="entries", state_update="after_reply", state_inject="both")
    url = f"/api/conversations/{cid}/state"

    async def op(name, expected=200, **extra):
        answer = await client.post(url, json={"fragment_id": "threads", "op": name, **extra})
        assert answer.status_code == expected, (name, answer.status_code, answer.text)

    async def entries():
        return next(f for f in (await client.get(url)).json()["fragments"] if f["fragment_id"] == "threads")

    return leaf, op, entries


async def test_a_hidden_entry_still_counts_and_showing_it_again_at_the_cap_is_not_refused(client, db, llm_mock):
    _, op, entries = await _list(client, "conv-cap-hidden", state_entry_cap=2)
    for text in ("The key is missing.", "Mira distrusts the captain."):
        await op("add", text=text)
    first, second = [e["entry_id"] for e in (await entries())["entries"]]
    for entry in (first, second):
        await op("hide_director", entry_id=entry)
    await op("add", expected=422, text="A third thread.")
    await op("show_director", entry_id=first)
    listed = await entries()
    assert listed["full"] is True and [e["hidden_director"] for e in listed["entries"]] == [False, True]
    # Every entry of the full list hidden from the Agent: its addition is still refused, because hidden entries count.
    await op("hide_director", entry_id=first)
    llm_mock.enqueue_director(_direct(moods=[]))
    llm_mock.enqueue_writer("She searches the deck.")
    llm_mock.enqueue_state(_state_call(threads=["A third thread."]))
    _, events = await _turn("conv-cap-hidden")
    request = _text([c for c in llm_mock.captured if c["pass"] == "state"][-1])
    assert "2 entries of this list are hidden from you on purpose" in request and "This list is full" in request
    rejected = [r["reason"] for event in events if event.get("event") == "state" for r in event["data"]["rejected"]]
    assert rejected == ["full"]
    assert [e["text"] for e in (await entries())["entries"]] == ["The key is missing.", "Mira distrusts the captain."]


async def test_a_hide_applies_only_on_branches_that_contain_its_message(client, db):
    root, op, entries = await _list(client, "conv-branches")
    await op("add", text="The key is missing.")
    entry = (await entries())["entries"][0]["entry_id"]
    one, _ = await dbmod.add_message("conv-branches", "user", "First way.", 1, parent_id=root, advance_leaf=True)
    await op("hide_writer", entry_id=entry)
    assert (await entries())["entries"][0]["hidden_writer"] is True
    await dbmod.add_message("conv-branches", "user", "Second way.", 1, parent_id=root, advance_leaf=True)
    assert (await entries())["entries"][0]["hidden_writer"] is False
    await dbmod.set_active_leaf("conv-branches", one)
    assert (await entries())["entries"][0]["hidden_writer"] is True


async def test_retiring_and_unretiring_later_moves_neither_turn_number(client, db):
    root, op, entries = await _list(client, "conv-tag-stays")
    second, _ = await dbmod.add_message("conv-tag-stays", "user", "Two.", 1, parent_id=root, advance_leaf=True)
    third, _ = await dbmod.add_message("conv-tag-stays", "assistant", "Three.", 2, parent_id=second, advance_leaf=True)
    await op("add", text="The key is missing.")
    entry = (await entries())["entries"][0]["entry_id"]
    fourth, _ = await dbmod.add_message("conv-tag-stays", "user", "Four.", 3, parent_id=third, advance_leaf=True)
    fifth, _ = await dbmod.add_message("conv-tag-stays", "assistant", "Five.", 4, parent_id=fourth, advance_leaf=True)
    await op("revise", entry_id=entry, text="The key is still missing.")
    sixth, _ = await dbmod.add_message("conv-tag-stays", "user", "Six.", 5, parent_id=fifth, advance_leaf=True)
    await op("retire", entry_id=entry)
    await dbmod.add_message("conv-tag-stays", "assistant", "Seven.", 6, parent_id=sixth, advance_leaf=True)
    await op("unretire", entry_id=entry)
    listed = (await entries())["entries"][0]
    assert (listed["text"], listed["first_turn"], listed["turn_index"]) == ("The key is still missing.", 2, 4)
    history = [row["op"] for row in (await client.get("/api/conversations/conv-tag-stays/state/history?fragment_id=threads")).json()]
    # History lists the newest change first.
    assert history == ["unretire", "retire", "revise", "add"]
