"""An entry added by hand for a chosen turn: it is recorded on that turn's message, and a later edit still shows the turn of the editing."""

import pytest

import backend.database as dbmod
from backend.core import StateOp
from backend.features.fragment_state import StateWriteError, apply_manual_ops, state_panel
from backend.pipeline import handle_regenerate
from tests.integration.test_scratch_carry_retired import TEXT, _panel, _queue, _start, _turn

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
    with pytest.raises(StateWriteError, match="added to a list"):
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
