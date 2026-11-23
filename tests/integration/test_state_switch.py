"""A state fragment's switch decides only whether the Agent writes it: its saved state is still sent, and still edited by hand."""

import json

import backend.database as dbmod
from backend.pipeline import handle_turn
from backend.pipeline.passes.state.contract import StateContract


def _row(fid: str, *, enabled: int, mode: str = "entries", update: str = "after_reply", inject: str = "both") -> dict:
    return {
        "id": fid,
        "label": fid,
        "description": "d",
        "field_type": "state",
        "state_mode": mode,
        "state_update": update,
        "state_inject": inject,
        "enabled": enabled,
    }


def _ids(fragments) -> list[str]:
    return [fragment.id for fragment in fragments]


def test_the_contract_keeps_a_switched_off_fragment_for_reading_only():
    rows = [
        _row("on", enabled=1),
        _row("off", enabled=0),
        _row("off_value", enabled=0, mode="value", update="before_writer", inject="director"),
        _row("silent", enabled=0, inject="off"),
    ]
    contract = StateContract.capture({"enable_agent": 1}, rows)

    assert _ids(contract.tool_fragments()) == ["on"]
    assert _ids(contract.after_reply()) == ["on"]
    assert _ids(contract.director_values()) == []
    assert contract.direct_scene_rows(rows) == []
    assert _ids(contract.to_writer()) == ["on", "off"]
    assert _ids(contract.to_director()) == ["on", "off", "off_value"]
    # The shared tool definitions still offer every defined fragment, so the switch never rewrites them.
    assert _ids(StateContract.defined({"enable_agent": 1}, rows).tool_fragments()) == ["on", "off", "silent"]


async def _drain(agen) -> list[dict]:
    return [ev async for ev in agen]


def _direct(**args) -> list[dict]:
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _injection(events: list[dict]) -> str:
    blocks = [e["data"]["injection_block"] for e in events if e.get("event") == "director_done"]
    return blocks[-1] if blocks else ""


def _director_request(llm_mock) -> str:
    content = [call for call in llm_mock.captured if call["pass"] == "director"][-1]["messages"][-1]["content"]
    return content if isinstance(content, str) else json.dumps(content)


async def test_the_director_is_shown_a_switched_off_value_and_does_not_change_it(client, db, llm_mock):
    cid = "conv-switch-value"
    await dbmod.create_conversation(cid, "state", "Bot", "a scenario")
    await client.post_checked(
        "/api/interactive-fragments",
        json={
            "id": "trust",
            "label": "Trust",
            "description": "Track the trust.",
            "field_type": "state",
            "state_mode": "value",
            "state_update": "before_writer",
            "state_inject": "both",
            "injection_label": "Trust",
        },
    )
    await client.put_checked("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    llm_mock.enqueue_director(_direct(trust="wary"))
    llm_mock.enqueue_writer("One.")
    assert "Trust: wary" in _injection(await _drain(handle_turn(cid, "one")))

    await client.put("/api/interactive-fragments/trust", json={"enabled": False})
    # The Director answers for the field although it is no longer asked for it.
    llm_mock.enqueue_director(_direct(trust="warming"))
    llm_mock.enqueue_writer("Two.")
    writer_block = _injection(await _drain(handle_turn(cid, "two")))

    request = _director_request(llm_mock)
    assert "Trust: wary" in request, "the saved value is still shown to the Director"
    assert "Saved state fields" not in request, "but it is not among the fields the Director keeps or changes"
    assert "Trust: wary" in writer_block
    assert "warming" not in writer_block
    path = await dbmod.get_messages(cid)
    view = await dbmod.fold_path_state(cid, [m["id"] for m in path])
    assert [entry.text for entry in view.active("trust")] == ["wary"]


async def test_the_seeded_notes_take_entries_by_hand_while_switched_off(client, db, llm_mock):
    cid = "conv-switch-notes"
    await dbmod.create_conversation(cid, "state", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    await client.put_checked("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    seeded = {row["id"]: row for row in (await client.get("/api/interactive-fragments")).json()}
    assert not seeded["notes"]["enabled"], "Notes ships switched off"

    await client.post_checked(
        f"/api/conversations/{cid}/state", json={"fragment_id": "notes", "op": "add", "text": "She fears deep water."}
    )
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("A reply.")
    writer_block = _injection(await _drain(handle_turn(cid, "hello")))

    assert "She fears deep water." in writer_block
    assert "She fears deep water." in _director_request(llm_mock)
    assert "state" not in [phase for phase, _ in llm_mock.calls], "nothing asks the Agent to write Notes"
