"""Scratch checks designed around the two visibility switches: what each model receives, and what the Agent may change."""

import json

import pytest

import backend.database as dbmod
from backend.pipeline import handle_turn

COMBOS = {"shown to both": [], "hidden from Writer": ["hide_writer"], "hidden from Director": ["hide_director"],
          "hidden from both": ["hide_director", "hide_writer"]}


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _request(llm_mock, name):
    content = [c for c in llm_mock.captured if c["pass"] == name][-1]["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


def _lines(text, *needles):
    return [line for line in text.split("\n") if any(needle in line for needle in needles)]


async def _start(client, cid, **fragment):
    await dbmod.create_conversation(cid, "toggles", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    payload = {"field_type": "state", "state_inject": "both", **fragment}
    created = await client.post("/api/interactive-fragments", json=payload)
    assert created.status_code == 200, created.text
    return f"/api/conversations/{cid}/state"


async def _op(client, url, fragment_id, op, **extra):
    answer = await client.post(url, json={"fragment_id": fragment_id, "op": op, **extra})
    assert answer.status_code == 200, answer.text


async def _entries(cid, fragment_id):
    path = await dbmod.get_messages(cid)
    view = await dbmod.fold_path_state(cid, [m["id"] for m in path])
    return view.active(fragment_id)


@pytest.mark.parametrize("combo", list(COMBOS))
async def test_a_value_the_director_fills(client, db, llm_mock, combo):
    cid = "conv-" + combo.replace(" ", "-")
    url = await _start(client, cid, id="place", label="Place", description="Where the scene is.", injection_label="Place",
                       state_mode="value", state_update="before_writer")
    await _op(client, url, "place", "set", text="Docks")
    entry = (await _entries(cid, "place"))[0].entry_id
    for op in COMBOS[combo]:
        await _op(client, url, "place", op, entry_id=entry)
    llm_mock.enqueue_director(_direct(place="Harbor"))
    llm_mock.enqueue_writer("She walks on.")
    events = [ev async for ev in handle_turn(cid, "hello")]
    director, writer = _request(llm_mock, "director"), _request(llm_mock, "writer")
    after = (await _entries(cid, "place"))[0]
    print(f"VALUE [{combo}] Director:", _lines(director, "* place:", "unavailable this turn") or ["(no saved value shown, field offered)"])
    print(f"VALUE [{combo}] Writer:", _lines(writer, "Place:") or ["(no Place line)"])
    print(f"VALUE [{combo}] stored after the Director returned Harbor:", after.text, "| protected:", after.protected)
    sees_director, sees_writer = "hide_director" not in COMBOS[combo], "hide_writer" not in COMBOS[combo]
    assert ("* place: Docks" in director) == sees_director
    assert ("unavailable this turn (leave empty): place" in director) == (not sees_director)
    assert bool(_lines(writer, "Place:")) == sees_writer
    assert after.text == ("Harbor" if sees_director else "Docks")
    assert after.protected is False
    assert [r for e in events if e.get("event") == "state" for r in e["data"]["rejected"]] == []


async def test_showing_again_gives_the_value_back_to_the_director_without_touching_protect(client, db, llm_mock):
    cid = "conv-toggle-back"
    url = await _start(client, cid, id="place", label="Place", description="Where the scene is.", injection_label="Place",
                       state_mode="value", state_update="before_writer")
    await _op(client, url, "place", "set", text="Docks")
    entry = (await _entries(cid, "place"))[0].entry_id
    await _op(client, url, "place", "hide_director", entry_id=entry)
    await _op(client, url, "place", "show_director", entry_id=entry)
    rows = await db.all("SELECT op FROM fragment_state_events WHERE conversation_id = ? ORDER BY id", (cid,))
    assert [r["op"] for r in rows] == ["add"]
    llm_mock.enqueue_director(_direct(place="Harbor"))
    llm_mock.enqueue_writer("She walks on.")
    _ = [ev async for ev in handle_turn(cid, "hello")]
    after = (await _entries(cid, "place"))[0]
    assert (after.text, after.protected, after.hidden_director) == ("Harbor", False, False)


@pytest.mark.parametrize("combo", list(COMBOS))
async def test_a_list_kept_by_the_maintenance_call(client, db, llm_mock, combo):
    cid = "conv-list-" + combo.replace(" ", "-")
    url = await _start(client, cid, id="threads", label="Threads", description="Unresolved plot threads.",
                       injection_label="Threads", state_mode="entries", state_update="after_reply")
    for text in ("The key is missing.", "Mira distrusts the captain."):
        await _op(client, url, "threads", "add", text=text)
    first = (await _entries(cid, "threads"))[0].entry_id
    for op in COMBOS[combo]:
        await _op(client, url, "threads", op, entry_id=first)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She searches the deck.")
    llm_mock.enqueue_state(_state_call(threads=["The key has not been found."]))
    _ = [ev async for ev in handle_turn(cid, "hello")]
    director, writer, keeper = _request(llm_mock, "director"), _request(llm_mock, "writer"), _request(llm_mock, "state")
    section = keeper[keeper.index("Threads --") : keeper.index("Each value or entry")].strip().split("\n")
    print(f"LIST [{combo}] Director is shown the key entry:", "The key is missing." in director)
    print(f"LIST [{combo}] Writer is shown the key entry:", "The key is missing." in writer)
    print(f"LIST [{combo}] maintenance request:", json.dumps(section))
    print(f"LIST [{combo}] entries afterwards:", [e.text for e in await _entries(cid, "threads")])
    sees_director, sees_writer = "hide_director" not in COMBOS[combo], "hide_writer" not in COMBOS[combo]
    assert ("The key is missing." in director) == sees_director
    assert ("The key is missing." in writer) == sees_writer
    assert ("The key is missing." in keeper) == sees_director
    assert ("hidden from you on purpose" in keeper) == (not sees_director)
    assert "Threads -- list, 2 of 12 entries" in keeper
    assert [e.text for e in await _entries(cid, "threads")] == ["The key is missing.", "Mira distrusts the captain.", "The key has not been found."]


async def test_a_value_kept_after_the_reply_and_hidden_from_the_director_cannot_be_rewritten(client, db, llm_mock):
    cid = "conv-after-reply-value"
    url = await _start(client, cid, id="mood_of_crew", label="Crew mood", description="How the crew feels.",
                       injection_label="Crew mood", state_mode="value", state_update="after_reply")
    await _op(client, url, "mood_of_crew", "set", text="Uneasy")
    entry = (await _entries(cid, "mood_of_crew"))[0].entry_id
    await _op(client, url, "mood_of_crew", "hide_director", entry_id=entry)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("The crew mutters.")
    llm_mock.enqueue_state(_state_call(mood_of_crew="Mutinous"))
    events = [ev async for ev in handle_turn(cid, "hello")]
    keeper = _request(llm_mock, "state")
    print("AFTER-REPLY VALUE maintenance request:", _lines(keeper, "Current value"))
    rejected = [(r["reason"], r["detail"]) for e in events if e.get("event") == "state" for r in e["data"]["rejected"]]
    print("AFTER-REPLY VALUE refused:", rejected)
    assert "Uneasy" not in keeper and "Current value: hidden from you on purpose" in keeper
    assert rejected == [("hidden", "Crew mood is hidden from the Director.")]
    assert (await _entries(cid, "mood_of_crew"))[0].text == "Uneasy"


async def test_a_protected_entry_is_listed_as_fixed(client, db, llm_mock):
    cid = "conv-protected-list"
    url = await _start(client, cid, id="threads", label="Threads", description="Unresolved plot threads.",
                       injection_label="Threads", state_mode="entries", state_update="after_reply")
    for text in ("The key is missing.", "Mira distrusts the captain."):
        await _op(client, url, "threads", "add", text=text)
    first = (await _entries(cid, "threads"))[0].entry_id
    await _op(client, url, "threads", "protect", entry_id=first)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She searches the deck.")
    llm_mock.enqueue_state(_state_call(retire=["e1", "fixed"]))
    events = [ev async for ev in handle_turn(cid, "hello")]
    keeper = _request(llm_mock, "state")
    print("PROTECTED LIST maintenance request:", json.dumps(_lines(keeper, "- [")))
    rejected = [(r["reason"], r["detail"]) for e in events if e.get("event") == "state" for r in e["data"]["rejected"]]
    print("PROTECTED LIST refused:", rejected)
    assert [line.split(" (turn")[0] for line in _lines(keeper, "- [")] == ["- [fixed] The key is missing.", "- [e1] Mira distrusts the captain."]
    assert [e.text for e in await _entries(cid, "threads")] == ["The key is missing."]


async def test_a_protected_value_kept_after_the_reply(client, db, llm_mock):
    cid = "conv-protected-value"
    url = await _start(client, cid, id="mood_of_crew", label="Crew mood", description="How the crew feels.",
                       injection_label="Crew mood", state_mode="value", state_update="after_reply")
    await _op(client, url, "mood_of_crew", "set", text="Uneasy")
    entry = (await _entries(cid, "mood_of_crew"))[0].entry_id
    await _op(client, url, "mood_of_crew", "protect", entry_id=entry)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("The crew mutters.")
    llm_mock.enqueue_state(_state_call(mood_of_crew="Mutinous"))
    events = [ev async for ev in handle_turn(cid, "hello")]
    keeper = _request(llm_mock, "state")
    print("PROTECTED VALUE maintenance request:", _lines(keeper, "Current value"))
    rejected = [(r["reason"], r["detail"]) for e in events if e.get("event") == "state" for r in e["data"]["rejected"]]
    print("PROTECTED VALUE refused:", rejected)
    assert _lines(keeper, "Current value") == ["Current value (fixed; leave this field empty): Uneasy"]
    assert rejected == [("protected", "Crew mood is protected.")]
    assert (await _entries(cid, "mood_of_crew"))[0].text == "Uneasy"

