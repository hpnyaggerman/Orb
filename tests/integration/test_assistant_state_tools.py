"""The assistant's tools for a chat's scene state: any state fragment's entries read, added, edited and retired, protected ones left as they are."""

import pytest

import backend.database as dbmod
from backend.api.assistant import build_tools
from backend.api.routes.assistant import resolve_view
from backend.api.schemas import AssistantViewContext
from backend.core import StateFragment, StateOp, fold_events, plan_state_ops
from backend.database import get_settings
from backend.features.assistant.contracts import ToolFailure
from backend.features.assistant.tools import CATEGORIES
from backend.features.fragment_state import StateWriteError, apply_manual_ops

CID = "conv-assistant-state"
STATE_TOOLS = {"read_chat_state", "add_state_entries", "edit_state_entry", "retire_state_entries"}


@pytest.fixture
async def chat(client, db):
    """A chat with one reply, the seeded list fragments (Notes, Inventory) and a one-value fragment, Trust."""
    await dbmod.create_conversation(CID, "state", "Bot", "a scenario")
    await dbmod.add_message(CID, "assistant", "Greeting.", 0, advance_leaf=True)
    await client.post_checked(
        "/api/interactive-fragments",
        json={
            "id": "trust",
            "label": "Trust",
            "description": "Track the trust.",
            "field_type": "state",
            "state_mode": "value",
            "state_update": "manual",
            "state_inject": "both",
            "injection_label": "Trust",
        },
    )
    return client


async def _by_hand(client, **body):
    await client.post_checked(f"/api/conversations/{CID}/state", json=body)


async def _panel(client) -> dict:
    panel = (await client.get(f"/api/conversations/{CID}/state")).json()
    return {fragment["fragment_id"]: fragment for fragment in panel["fragments"]}


async def _entries(client, fragment_id: str) -> dict:
    """A fragment's active entries by their text."""
    return {entry["text"]: entry for entry in (await _panel(client))[fragment_id]["entries"]}


async def _tools() -> dict:
    view = await resolve_view(AssistantViewContext(mode="chat", conversation_id=CID))
    return {tool.name: tool for tool in build_tools(await get_settings(), view)}


async def _use(name: str, **arguments):
    tools = await _tools()
    return await tools[name].run(tools[name].arguments(**arguments))


async def test_the_read_names_each_entry_and_marks_a_protected_one(chat):
    for text in ("plain", "kept", "gone"):
        await _by_hand(chat, fragment_id="notes", op="add", text=text)
    notes = await _entries(chat, "notes")
    await _by_hand(chat, fragment_id="notes", op="protect", entry_id=notes["kept"]["entry_id"])
    await _by_hand(chat, fragment_id="notes", op="retire", entry_id=notes["gone"]["entry_id"])

    read = (await _use("read_chat_state")).data
    shown = {entry["text"]: entry for entry in next(f for f in read["fragments"] if f["fragment_id"] == "notes")["entries"]}

    assert set(shown) == {"plain", "kept"}, "a retired entry is not listed"
    assert shown["plain"]["entry_id"] == notes["plain"]["entry_id"], "an entry is named by the id the tools take"
    assert shown["kept"].get("protected") is True
    assert "protected" not in shown["plain"]


async def test_entries_are_added_to_any_fragment_several_at_once(chat):
    added = await _use("add_state_entries", fragment_id="notes", texts=["She fears deep water.", "He owes her a favour."])

    notes = await _entries(chat, "notes")
    assert set(notes) == {"She fears deep water.", "He owes her a favour."}
    assert {entry["source"] for entry in notes.values()} == {"user"}, "recorded as the State tab records a change by hand"
    assert {entry["entry_id"] for entry in added.data["added"]} == {entry["entry_id"] for entry in notes.values()}
    assert {"kind": "chat_state", "conversation_id": CID} in added.committed

    # A fragment that is switched off and one the Agent writes take entries too.
    await _use("add_state_entries", fragment_id="inventory", texts=["A brass key."])
    assert set(await _entries(chat, "inventory")) == {"A brass key."}

    # All or none: one text that cannot be added keeps the other out as well.
    with pytest.raises(ToolFailure, match="Nothing was changed"):
        await _use("add_state_entries", fragment_id="notes", texts=["A new fact.", "She fears deep water."])
    assert "A new fact." not in await _entries(chat, "notes")

    await chat.put_checked("/api/settings", json={"state_entry_cap": 3})
    with pytest.raises(ToolFailure, match="Nothing was changed"):
        await _use("add_state_entries", fragment_id="notes", texts=["Third.", "Fourth."])
    assert len(await _entries(chat, "notes")) == 2

    with pytest.raises(ToolFailure, match="no state fragment"):
        await _use("add_state_entries", fragment_id="nowhere", texts=["x"])


async def test_entries_are_added_for_an_earlier_turn_of_the_branch(chat):
    parent = (await dbmod.get_active_path(CID))[-1]["id"]
    for turn, (role, text) in enumerate([("user", "One."), ("assistant", "Two.")], start=1):
        parent, _ = await dbmod.add_message(CID, role, text, turn, parent_id=parent, advance_leaf=True)

    read = (await _use("read_messages")).data["messages"]
    assert [(row["number"], row["turn_index"]) for row in read] == [(1, 0), (2, 1), (3, 2)], "a message names its turn"

    added = await _use("add_state_entries", fragment_id="notes", texts=["She fears water."], turn=1)
    assert added.data["turn"] == 1 and "turn 1" in added.summary
    note = (await _entries(chat, "notes"))["She fears water."]
    assert (note["first_turn"], note["turn_index"]) == (1, 1)

    await _use("edit_state_entry", entry_id=note["entry_id"], text="She fears deep water.")
    edited = (await _entries(chat, "notes"))["She fears deep water."]
    assert (edited["first_turn"], edited["turn_index"]) == (1, 2), "an edit shows the turn it was made at"

    latest = await _use("add_state_entries", fragment_id="notes", texts=["Of now."])
    assert "turn" not in latest.data
    assert (await _entries(chat, "notes"))["Of now."]["first_turn"] == 2

    with pytest.raises(ToolFailure, match="no turn 9.*Nothing was changed"):
        await _use("add_state_entries", fragment_id="notes", texts=["Never."], turn=9)
    with pytest.raises(ToolFailure, match="added to a list.*Nothing was changed"):
        await _use("add_state_entries", fragment_id="trust", texts=["wary"], turn=1)
    assert await _entries(chat, "trust") == {}


async def test_an_edit_changes_the_turn_an_entry_is_recorded_for(chat):
    parent = (await dbmod.get_active_path(CID))[-1]["id"]
    for turn, (role, text) in enumerate([("user", "One."), ("assistant", "Two.")], start=1):
        parent, _ = await dbmod.add_message(CID, role, text, turn, parent_id=parent, advance_leaf=True)
    await _use("add_state_entries", fragment_id="notes", texts=["She fears water."])
    note = (await _entries(chat, "notes"))["She fears water."]
    assert note["first_turn"] == 2

    # The turn alone: the text stays as it is.
    moved = await _use("edit_state_entry", entry_id=note["entry_id"], turn=0)
    assert moved.data["edited"] == {"entry_id": note["entry_id"], "fragment_id": "notes", "text": "She fears water.", "turn": 0}
    assert "turn 0" in moved.summary and {"kind": "chat_state", "conversation_id": CID} in moved.committed
    assert (await _entries(chat, "notes"))["She fears water."]["first_turn"] == 0

    # Text and turn together.
    both = await _use("edit_state_entry", entry_id=note["entry_id"], text="She fears deep water.", turn=1)
    assert "turn 1" in both.summary
    edited = (await _entries(chat, "notes"))["She fears deep water."]
    assert (edited["first_turn"], edited["turn_index"]) == (1, 2)

    # As it already is: nothing changes, and nothing is reported as changed.
    same = await _use("edit_state_entry", entry_id=note["entry_id"], turn=1)
    assert "nothing changed" in same.summary and not same.committed

    with pytest.raises(ToolFailure, match="new text, the turn"):
        await _use("edit_state_entry", entry_id=note["entry_id"])
    with pytest.raises(ToolFailure, match="no turn 9.*Nothing was changed"):
        await _use("edit_state_entry", entry_id=note["entry_id"], turn=9)

    # A protected entry keeps its turn, and a one-value fragment's value takes none.
    await _by_hand(chat, fragment_id="notes", op="protect", entry_id=note["entry_id"])
    with pytest.raises(ToolFailure, match="protected.*Nothing was changed"):
        await _use("edit_state_entry", entry_id=note["entry_id"], turn=0)
    assert (await _entries(chat, "notes"))["She fears deep water."]["first_turn"] == 1
    await _use("add_state_entries", fragment_id="trust", texts=["wary"])
    value = (await _entries(chat, "trust"))["wary"]
    with pytest.raises(ToolFailure, match="list entry.*Nothing was changed"):
        await _use("edit_state_entry", entry_id=value["entry_id"], turn=0)


async def test_a_one_value_fragment_takes_a_value_only_while_it_has_none(chat):
    await _use("add_state_entries", fragment_id="trust", texts=["wary"])
    assert set(await _entries(chat, "trust")) == {"wary"}

    with pytest.raises(ToolFailure, match="edit_state_entry"):
        await _use("add_state_entries", fragment_id="trust", texts=["warming"])
    assert set(await _entries(chat, "trust")) == {"wary"}

    await _by_hand(chat, fragment_id="trust", op="clear")
    with pytest.raises(ToolFailure, match="one value"):
        await _use("add_state_entries", fragment_id="trust", texts=["wary", "warming"])
    assert await _entries(chat, "trust") == {}


async def test_an_entry_is_edited_by_its_id_alone(chat):
    await _by_hand(chat, fragment_id="notes", op="add", text="She fears water.")
    await _by_hand(chat, fragment_id="trust", op="set", text="wary")
    note = (await _entries(chat, "notes"))["She fears water."]["entry_id"]
    value = (await _entries(chat, "trust"))["wary"]["entry_id"]

    edited = await _use("edit_state_entry", entry_id=note, text="She fears deep water.")
    await _use("edit_state_entry", entry_id=value, text="warming")

    assert set(await _entries(chat, "notes")) == {"She fears deep water."}
    assert (await _entries(chat, "notes"))["She fears deep water."]["entry_id"] == note, "the entry keeps its id"
    assert set(await _entries(chat, "trust")) == {"warming"}
    assert edited.data["edited"] == {"entry_id": note, "fragment_id": "notes", "text": "She fears deep water."}

    with pytest.raises(ToolFailure, match="No active entry"):
        await _use("edit_state_entry", entry_id="feedfacecafe", text="x")


async def test_entries_of_several_fragments_are_retired_in_one_call(chat):
    await _by_hand(chat, fragment_id="notes", op="add", text="An old note.")
    await _by_hand(chat, fragment_id="notes", op="add", text="A note to keep.")
    await _by_hand(chat, fragment_id="inventory", op="add", text="A spent torch.")
    await _by_hand(chat, fragment_id="trust", op="set", text="wary")
    # The chat moves on, so the entries belong to an earlier message: one added and retired on the same message leaves
    # nothing behind, in the State tab as here.
    leaf = (await dbmod.get_conversation(CID))["active_leaf_id"]
    await dbmod.add_message(CID, "user", "Later.", 1, parent_id=leaf, advance_leaf=True)
    ids = [
        (await _entries(chat, "notes"))["An old note."]["entry_id"],
        (await _entries(chat, "inventory"))["A spent torch."]["entry_id"],
        (await _entries(chat, "trust"))["wary"]["entry_id"],
    ]

    retired = await _use("retire_state_entries", entry_ids=ids)

    assert set(await _entries(chat, "notes")) == {"A note to keep."}
    assert await _entries(chat, "inventory") == {}
    assert await _entries(chat, "trust") == {}
    assert sorted(entry["entry_id"] for entry in retired.data["retired"]) == sorted(ids)
    kept_for_unretire = [entry["text"] for entry in (await _panel(chat))["notes"]["retired"]]
    assert kept_for_unretire == ["An old note."], "retired as the State tab retires, so the user can bring it back"


async def test_a_protected_entry_is_left_as_it_is(chat):
    for text in ("plain", "kept", "unseen"):
        await _by_hand(chat, fragment_id="notes", op="add", text=text)
    await _by_hand(chat, fragment_id="trust", op="set", text="wary")
    notes = await _entries(chat, "notes")
    kept, plain, unseen = (notes[text]["entry_id"] for text in ("kept", "plain", "unseen"))
    value = (await _entries(chat, "trust"))["wary"]["entry_id"]
    await _by_hand(chat, fragment_id="notes", op="protect", entry_id=kept)
    await _by_hand(chat, fragment_id="trust", op="protect", entry_id=value)
    await _by_hand(chat, fragment_id="notes", op="hide_director", entry_id=unseen)
    await _by_hand(chat, fragment_id="notes", op="hide_writer", entry_id=unseen)

    with pytest.raises(ToolFailure, match="protected"):
        await _use("edit_state_entry", entry_id=kept, text="rewritten")
    with pytest.raises(ToolFailure, match="protected"):
        await _use("edit_state_entry", entry_id=value, text="warming")
    with pytest.raises(ToolFailure, match="protected"):
        await _use("retire_state_entries", entry_ids=[value])
    # One protected entry among them keeps the others too, and the refusal names it.
    with pytest.raises(ToolFailure, match=kept) as refused:
        await _use("retire_state_entries", entry_ids=[plain, kept])
    assert "Nothing was changed" in str(refused.value)
    assert set(await _entries(chat, "notes")) == {"plain", "kept", "unseen"}
    assert set(await _entries(chat, "trust")) == {"wary"}

    # Hiding an entry from the models does not protect it.
    await _use("edit_state_entry", entry_id=unseen, text="seen by the assistant")
    await _use("retire_state_entries", entry_ids=[unseen])
    assert set(await _entries(chat, "notes")) == {"plain", "kept"}

    # The user lifts the protection in the State tab; then the entry is the assistant's to change.
    await _by_hand(chat, fragment_id="notes", op="unprotect", entry_id=kept)
    await _use("edit_state_entry", entry_id=kept, text="rewritten")
    assert set(await _entries(chat, "notes")) == {"plain", "rewritten"}


async def test_a_removed_fragments_saved_state_is_not_changed(chat):
    await _by_hand(chat, fragment_id="trust", op="set", text="wary")
    value = (await _entries(chat, "trust"))["wary"]["entry_id"]
    assert (await chat.delete("/api/interactive-fragments/trust")).status_code == 200

    with pytest.raises(ToolFailure, match="read-only"):
        await _use("edit_state_entry", entry_id=value, text="warming")
    with pytest.raises(ToolFailure, match="read-only"):
        await _use("retire_state_entries", entry_ids=[value])
    with pytest.raises(ToolFailure, match="no state fragment"):
        await _use("add_state_entries", fragment_id="trust", texts=["warming"])
    assert set(await _entries(chat, "trust")) == {"wary"}


async def test_the_tools_are_one_group_of_their_own(chat):
    group = next(category for category in CATEGORIES if category.id == "state")
    assert group.tools == STATE_TOOLS
    assert not any(category.tools & STATE_TOOLS for category in CATEGORIES if category.id != "state")
    assert STATE_TOOLS <= set(await _tools())

    await chat.put_checked("/api/settings", json={"assistant_tool_groups": {"state": False}})
    assert not STATE_TOOLS & set(await _tools()), "switched off, the assistant neither reads nor changes scene state"

    await chat.put_checked("/api/settings", json={"assistant_tool_groups": {"chats": False}})
    assert STATE_TOOLS <= set(await _tools()), "the group does not depend on another one"


async def test_a_chat_that_is_generating_is_left_alone(chat):
    from backend.api import deps

    async with deps.idle_chat_admission(CID):
        with pytest.raises(ToolFailure, match="generating right now"):
            await _use("add_state_entries", fragment_id="notes", texts=["A fact."])
    assert await _entries(chat, "notes") == {}


def test_protection_binds_a_writer_that_is_told_to_keep_it():
    fragments = {
        "notes": StateFragment("notes", "Notes", "Notes", "", mode="entries", update="manual"),
        "trust": StateFragment("trust", "Trust", "Trust", "", mode="value", update="manual"),
    }
    events = [
        {"fragment_id": "notes", "entry_id": "n1", "op": "add", "text": "kept", "mode": "entries"},
        {"fragment_id": "notes", "entry_id": "n1", "op": "protect", "text": "kept", "mode": "entries"},
        {"fragment_id": "notes", "entry_id": "n2", "op": "add", "text": "plain", "mode": "entries"},
        {"fragment_id": "trust", "entry_id": "t1", "op": "add", "text": "wary", "mode": "value"},
        {"fragment_id": "trust", "entry_id": "t1", "op": "protect", "text": "wary", "mode": "value"},
    ]
    changes = [
        StateOp("revise", "notes", text="rewritten", entry_id="n1"),
        StateOp("retire", "notes", entry_id="n1"),
        StateOp("set", "trust", text="warming"),
        StateOp("clear", "trust"),
        StateOp("revise", "trust", text="warming", entry_id="t1"),
        StateOp("retire", "trust", entry_id="t1"),
        StateOp("revise", "notes", text="plain, rewritten", entry_id="n2"),
        StateOp("add", "notes", text="new"),
    ]

    made, refused = plan_state_ops(changes, fragments, fold_events(events), source="user", keep_protected=True)
    assert [(r.op, r.entry or r.fragment_id, r.reason) for r in refused] == [
        ("revise", "n1", "protected"),
        ("retire", "n1", "protected"),
        ("set", "trust", "protected"),
        ("clear", "trust", "protected"),
        ("revise", "t1", "protected"),
        ("retire", "t1", "protected"),
    ]
    assert [(event["op"], event["entry_id"] if event["op"] != "add" else event["text"]) for event in made] == [
        ("revise", "n2"),
        ("add", "new"),
    ]

    # The user's own hand is not bound.
    made, refused = plan_state_ops(changes[:2], fragments, fold_events(events), source="user")
    assert not refused and [event["op"] for event in made] == ["revise", "retire"]


async def test_several_changes_are_committed_together_or_not_at_all(chat):
    await _by_hand(chat, fragment_id="notes", op="add", text="kept")
    kept = (await _entries(chat, "notes"))["kept"]["entry_id"]
    await _by_hand(chat, fragment_id="notes", op="protect", entry_id=kept)
    wanted = [
        StateOp("add", "notes", text="A new note."),
        StateOp("add", "inventory", text="A brass key."),
        StateOp("retire", "notes", entry_id=kept),
    ]

    with pytest.raises(StateWriteError) as refused:
        await apply_manual_ops(CID, wanted, keep_protected=True)
    assert [(r.op, r.entry, r.reason) for r in refused.value.refusals] == [("retire", kept, "protected")]
    assert set(await _entries(chat, "notes")) == {"kept"} and await _entries(chat, "inventory") == {}

    # By the user's own hand the same three go through, in one step for both fragments.
    await apply_manual_ops(CID, wanted)
    assert set(await _entries(chat, "notes")) == {"A new note."}
    assert set(await _entries(chat, "inventory")) == {"A brass key."}
