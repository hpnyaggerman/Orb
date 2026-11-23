"""The turn a list entry is recorded for: chosen when it is added, changed when it is edited, while an edit of its text still shows the turn of the editing."""

import pytest

import backend.database as dbmod
from backend.core import StateOp
from backend.features.fragment_state import StateWriteError, apply_manual_ops, state_panel
from backend.pipeline import handle_regenerate, handle_turn
from tests.integration.test_scratch_carry_retired import TEXT, _direct, _panel, _queue, _start, _state_call, _turn

CID = "conv-note-turn"


@pytest.fixture
async def chat(client, db):
    """A chat of four messages, turns 0 to 3, on one branch."""
    await dbmod.create_conversation(CID, "state", "Bot", "a scenario")
    parent = None
    for turn, (role, text) in enumerate(
        [("assistant", "Greeting."), ("user", "One."), ("assistant", "Two."), ("user", "Three.")]
    ):
        parent, _ = await dbmod.add_message(CID, role, text, turn, parent_id=parent, advance_leaf=True)
    return client


async def _notes() -> dict:
    panel = await state_panel(CID)
    return {entry["text"]: entry for entry in next(f for f in panel["fragments"] if f["fragment_id"] == "notes")["entries"]}


async def test_a_note_is_recorded_for_the_turn_chosen_and_an_edit_shows_the_turn_of_the_editing(chat):
    await apply_manual_ops(CID, [StateOp("add", "notes", text="She fears water.")], at_turn=1)
    await apply_manual_ops(CID, [StateOp("add", "notes", text="A note of now.")])

    notes = await _notes()
    assert (notes["She fears water."]["first_turn"], notes["She fears water."]["turn_index"]) == (1, 1)
    assert (notes["A note of now."]["first_turn"], notes["A note of now."]["turn_index"]) == (3, 3)

    entry_id = notes["She fears water."]["entry_id"]
    await apply_manual_ops(CID, [StateOp("revise", "notes", text="She fears deep water.", entry_id=entry_id)])
    edited = (await _notes())["She fears deep water."]
    assert (edited["first_turn"], edited["turn_index"]) == (1, 3), "first recorded at the chosen turn, last edited now"

    # The latest turn named outright is the latest message: the entry joins its draft, where adding and retiring leave nothing.
    await apply_manual_ops(CID, [StateOp("add", "notes", text="Of the latest.")], at_turn=3)
    latest = (await _notes())["Of the latest."]
    assert latest["first_turn"] == 3
    await apply_manual_ops(CID, [StateOp("retire", "notes", entry_id=latest["entry_id"])])
    panel = next(f for f in (await state_panel(CID))["fragments"] if f["fragment_id"] == "notes")
    assert "Of the latest." not in [e["text"] for e in panel["entries"] + panel["retired"]]


async def test_a_turn_is_for_an_added_entry_of_this_branch_only(chat):
    with pytest.raises(StateWriteError, match="no turn 9"):
        await apply_manual_ops(CID, [StateOp("add", "notes", text="x")], at_turn=9)
    await apply_manual_ops(CID, [StateOp("add", "notes", text="kept")], at_turn=1)
    entry_id = (await _notes())["kept"]["entry_id"]
    with pytest.raises(StateWriteError, match="added to a list, or with one list entry that is edited"):
        await apply_manual_ops(CID, [StateOp("retire", "notes", entry_id=entry_id)], at_turn=1)
    with pytest.raises(StateWriteError, match="Already an active entry"):
        await apply_manual_ops(CID, [StateOp("add", "notes", text="kept")], at_turn=2)
    assert set(await _notes()) == {"kept"}


async def test_the_state_tab_route_takes_the_turn(chat):
    added = await chat.post(
        f"/api/conversations/{CID}/state", json={"fragment_id": "notes", "op": "add", "text": "Early.", "turn": 2}
    )
    assert added.status_code == 200, added.text
    assert (await _notes())["Early."]["first_turn"] == 2
    refused = await chat.post(
        f"/api/conversations/{CID}/state", json={"fragment_id": "notes", "op": "add", "text": "Never.", "turn": 9}
    )
    assert refused.status_code == 422 and "no turn 9" in refused.text


async def test_a_note_for_an_earlier_turn_belongs_to_that_turns_message(chat):
    await apply_manual_ops(CID, [StateOp("add", "notes", text="Of turn three.")])
    await apply_manual_ops(CID, [StateOp("add", "notes", text="Of turn one.")], at_turn=1)
    assert list(await _notes()) == ["Of turn one.", "Of turn three."], "listed where its turn puts it"

    message_of = {m["turn_index"]: m["id"] for m in await dbmod.get_active_path(CID)}
    # Another reply to turn 1: that branch holds turn 1 and not turn 3.
    await dbmod.add_message(CID, "assistant", "Another two.", 2, parent_id=message_of[1], advance_leaf=True)
    assert list(await _notes()) == ["Of turn one."]
    # Another message after the greeting: that branch leaves before turn 1.
    await dbmod.add_message(CID, "user", "Another one.", 1, parent_id=message_of[0], advance_leaf=True)
    assert await _notes() == {}


async def test_the_state_tab_is_given_the_turns_of_the_branch(chat):
    leaf = (await dbmod.get_active_path(CID))[-1]["id"]
    await dbmod.add_message(CID, "assistant", "First line.\n\nSecond   line " + "y" * 100, 4, parent_id=leaf, advance_leaf=True)

    turns = (await state_panel(CID))["turns"]

    assert turns[:4] == [
        {"turn_index": 0, "role": "assistant", "preview": "Greeting."},
        {"turn_index": 1, "role": "user", "preview": "One."},
        {"turn_index": 2, "role": "assistant", "preview": "Two."},
        {"turn_index": 3, "role": "user", "preview": "Three."},
    ]
    assert turns[4] == {"turn_index": 4, "role": "assistant", "preview": ("First line. Second line " + "y" * 100)[:60]}


async def test_a_note_recorded_for_a_reply_is_carried_when_that_reply_is_regenerated(client, db, llm_mock):
    cid = "conv-note-turn-regenerated"
    url = await _start(client, cid)
    await _turn(llm_mock, cid)
    await _turn(llm_mock, cid)
    made = await client.post(url, json={"fragment_id": "threads", "op": "add", "text": TEXT, "turn": 2})
    assert made.status_code == 200, made.text
    first_reply = next(m for m in await dbmod.get_active_path(cid) if m["turn_index"] == 2)
    assert first_reply["role"] == "assistant"

    _queue(llm_mock, "Another reply.")
    _ = [event async for event in handle_regenerate(cid, first_reply["id"])]

    path = await dbmod.get_active_path(cid)
    assert path[-1]["turn_index"] == 2 and path[-1]["id"] != first_reply["id"], "the branch now ends on the new reply"
    assert [(e["text"], e["first_turn"]) for e in (await _panel(client, url))["entries"]] == [(TEXT, 2)]


async def _edit(entry_id: str, turn: int, text: str | None = None) -> list:
    """Edit an entry as the State tab's editor does: its text, the one it has unless another is given, and its turn."""
    current = next(entry for entry in (await _notes()).values() if entry["entry_id"] == entry_id)
    return await apply_manual_ops(
        CID, [StateOp("revise", "notes", text=text or current["text"], entry_id=entry_id)], at_turn=turn
    )


async def test_the_turn_an_entry_is_recorded_for_can_be_changed(chat):
    await apply_manual_ops(CID, [StateOp("add", "notes", text="Of turn three.")])
    await apply_manual_ops(CID, [StateOp("add", "notes", text="A note.")])
    note = (await _notes())["A note."]
    assert note["first_turn"] == 3

    assert await _edit(note["entry_id"], 1) == [], "its text is not changed, so no change of text is recorded"
    notes = await _notes()
    assert list(notes) == ["A note.", "Of turn three."], "listed where its turn puts it"
    moved = notes["A note."]
    assert (moved["first_turn"], moved["turn_index"], moved["entry_id"]) == (1, 1, note["entry_id"])

    await _edit(note["entry_id"], 2)
    assert (await _notes())["A note."]["first_turn"] == 2, "to a later turn as well"

    # Its text changed in the same edit: recorded for the chosen turn, last edited at the turn of the editing.
    await _edit(note["entry_id"], 0, text="A better note.")
    better = (await _notes())["A better note."]
    assert (better["first_turn"], better["turn_index"], better["entry_id"]) == (0, 3, note["entry_id"])

    history = (await chat.get(f"/api/conversations/{CID}/state/history", params={"fragment_id": "notes"})).json()
    assert [(h["op"], h["turn_index"]) for h in history if h["entry_id"] == note["entry_id"]] == [("revise", 3), ("add", 0)]

    # Onto the latest message, where that change of text was made: the record joins the draft there, and stays one entry.
    await _edit(note["entry_id"], 3)
    notes = await _notes()
    assert len(notes) == 2 and (notes["A better note."]["first_turn"], notes["A better note."]["entry_id"]) == (
        3,
        note["entry_id"],
    )


async def test_an_entry_still_in_the_latest_messages_draft_is_moved_out_of_it(chat):
    await apply_manual_ops(CID, [StateOp("add", "notes", text="A note.")])
    entry_id = (await _notes())["A note."]["entry_id"]
    await apply_manual_ops(CID, [StateOp("hide_writer", "notes", entry_id=entry_id)])

    await _edit(entry_id, 1, text="A changed note.")

    note = (await _notes())["A changed note."]
    assert (note["first_turn"], note["turn_index"], note["hidden_writer"]) == (1, 3, True)
    assert list(await _notes()) == ["A changed note."], "one entry, not a second record of it"
    # Recorded on turn 1's message now, it is no longer undone by a retire on the latest one.
    await apply_manual_ops(CID, [StateOp("retire", "notes", entry_id=entry_id)])
    panel = next(f for f in (await state_panel(CID))["fragments"] if f["fragment_id"] == "notes")
    assert [e["text"] for e in panel["retired"]] == ["A changed note."]


async def test_an_entry_is_not_recorded_past_its_next_change(chat):
    await apply_manual_ops(CID, [StateOp("add", "notes", text="A note.")], at_turn=1)
    entry_id = (await _notes())["A note."]["entry_id"]
    await apply_manual_ops(CID, [StateOp("revise", "notes", text="A changed note.", entry_id=entry_id)])
    leaf = (await dbmod.get_active_path(CID))[-1]["id"]
    for turn, role in ((4, "assistant"), (5, "user")):
        leaf, _ = await dbmod.add_message(CID, role, f"Turn {turn}.", turn, parent_id=leaf, advance_leaf=True)

    with pytest.raises(StateWriteError, match="changed at turn 3"):
        await _edit(entry_id, 4)
    assert (await _notes())["A changed note."]["first_turn"] == 1

    await _edit(entry_id, 3)
    note = (await _notes())["A changed note."]
    assert (note["first_turn"], note["turn_index"]) == (3, 3), "the turn of that change still holds its record"
    await _edit(entry_id, 0)
    note = (await _notes())["A changed note."]
    assert (note["first_turn"], note["turn_index"]) == (0, 3)

    with pytest.raises(StateWriteError, match="no turn 9"):
        await _edit(entry_id, 9)


async def test_a_moved_entry_belongs_to_its_new_turns_message(chat):
    await apply_manual_ops(CID, [StateOp("add", "notes", text="A note.")], at_turn=1)
    entry_id = (await _notes())["A note."]["entry_id"]
    message_of = {m["turn_index"]: m["id"] for m in await dbmod.get_active_path(CID)}
    other, _ = await dbmod.add_message(CID, "assistant", "Another two.", 2, parent_id=message_of[1], advance_leaf=True)
    assert list(await _notes()) == ["A note."]

    await dbmod.set_active_leaf(CID, message_of[3])
    await _edit(entry_id, 2)
    await dbmod.set_active_leaf(CID, other)
    assert await _notes() == {}, "the other reply to turn 1 does not hold the message the entry is recorded on now"

    await dbmod.set_active_leaf(CID, message_of[3])
    await _edit(entry_id, 0)
    await dbmod.set_active_leaf(CID, other)
    assert (await _notes())["A note."]["first_turn"] == 0


async def test_a_moved_entry_of_the_agents_is_the_users_and_is_carried_as_such(client, db, llm_mock):
    cid = "conv-note-turn-moved"
    url = await _start(client, cid)
    await _turn(llm_mock, cid)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("Reply.")
    llm_mock.enqueue_state(_state_call(threads=[TEXT]))
    _ = [event async for event in handle_turn(cid, "go on")]
    entry = (await _panel(client, url))["entries"][0]
    assert (entry["source"], entry["first_turn"]) == ("agent", 4)

    moved = await client.post(
        url, json={"fragment_id": "threads", "op": "revise", "entry_id": entry["entry_id"], "text": TEXT, "turn": 2}
    )
    assert moved.status_code == 200, moved.text
    entry = (await _panel(client, url))["entries"][0]
    assert (entry["source"], entry["first_turn"], entry["turn_index"]) == ("user", 2, 2)

    first_reply = next(m for m in await dbmod.get_active_path(cid) if m["turn_index"] == 2)
    _queue(llm_mock, "Another reply.")
    _ = [event async for event in handle_regenerate(cid, first_reply["id"])]
    assert (await dbmod.get_active_path(cid))[-1]["turn_index"] == 2
    assert [(e["text"], e["first_turn"]) for e in (await _panel(client, url))["entries"]] == [(TEXT, 2)]
