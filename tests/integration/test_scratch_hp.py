"""Scratch checks designed around a hidden and a protected single value that the Director fills before the Writer."""

import json

import backend.database as dbmod
from backend.pipeline import handle_turn


async def _scene(client, cid, op):
    await dbmod.create_conversation(cid, "state", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    payload = {"id": "place", "label": "Place", "description": "Where the scene is.", "field_type": "state", "state_mode": "value",
               "state_update": "before_writer", "state_inject": "both", "injection_label": "Place"}
    assert (await client.post("/api/interactive-fragments", json=payload)).status_code == 200
    assert (await client.post(f"/api/conversations/{cid}/state", json={"fragment_id": "place", "op": "set", "text": "Docks"})).status_code == 200
    panel = (await client.get(f"/api/conversations/{cid}/state")).json()
    entry = next(f for f in panel["fragments"] if f["fragment_id"] == "place")["entries"][0]["entry_id"]
    assert (await client.post(f"/api/conversations/{cid}/state", json={"fragment_id": "place", "op": op, "entry_id": entry})).status_code == 200


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _sent(llm_mock, name):
    return [json.dumps(c["messages"][-1]["content"]) for c in llm_mock.captured if c["pass"] == name]


async def test_a_hidden_value_stays_out_of_the_writer_and_is_still_shown_to_its_updater(client, db, llm_mock):
    await _scene(client, "conv-hidden", "hide_writer")
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She walks on.")
    _ = [ev async for ev in handle_turn("conv-hidden", "hello")]
    assert all("Docks" not in text for text in _sent(llm_mock, "writer"))
    assert any("Docks" in text for text in _sent(llm_mock, "director"))


async def test_a_protected_value_is_not_offered_and_a_returned_one_is_not_applied(client, db, llm_mock):
    await _scene(client, "conv-protected", "protect")
    llm_mock.enqueue_director(_direct(place="Harbor"))
    llm_mock.enqueue_writer("She walks on.")
    events = [ev async for ev in handle_turn("conv-protected", "hello")]
    director = _sent(llm_mock, "director")[0]
    assert "unavailable this turn (leave empty): place" in director and "Docks" in director
    path = await dbmod.get_messages("conv-protected")
    view = await dbmod.fold_path_state("conv-protected", [m["id"] for m in path])
    assert [entry.text for entry in view.active("place")] == ["Docks"]
    rejected = [r for e in events if e.get("event") == "state" for r in e["data"]["rejected"]]
    assert rejected == []
