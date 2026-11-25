"""Scratch checks designed around three fixes to the fragment id renaming.

Ids are shown to models in wire form (lowercase, hyphens as underscores) and replies are renamed back to the stored ids. The
checks: the Director's combined call keeps a live field's value and names only resting fields as unavailable; the reader also
recognises the tool's own keys in another spelling; exactly three tools are keyed by fragment ids.
"""

import json
import typing

import backend.database as dbmod
from backend.api.schemas import InteractiveFragmentCreate
from backend.core import fold_key
from backend.pipeline import handle_turn
from backend.pipeline.config import build_writer_tools_blob


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": args}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _request(llm_mock, name):
    content = [c for c in llm_mock.captured if c["pass"] == name][-1]["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


async def _start(client, cid):
    await dbmod.create_conversation(cid, "wire", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        assert (await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})).status_code == 200
    assert (await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})).status_code == 200


async def _fragment(client, fid, label, **extra):
    payload = {"id": fid, "label": label, "description": f"What the {label.lower()} is.", "field_type": "string",
               "injection_label": label, **extra}
    created = await client.post("/api/interactive-fragments", json=payload)
    assert created.status_code == 200, created.text


async def _turn(cid, text):
    events = [event async for event in handle_turn(cid, text)]
    return next(event["data"] for event in events if event.get("event") == "director_done"), events


async def test_a_live_field_keeps_its_value_under_its_stored_id(client, db, llm_mock):
    await _start(client, "conv-wire-kept")
    await _fragment(client, "Stage-Note", "Weather")
    await _fragment(client, "Plot-Twist", "Surprise", cooldown_turns=2)
    llm_mock.enqueue_director(_direct(moods=[], stage_note="Rain.", plot_twist="A stranger arrives."))
    llm_mock.enqueue_writer("She walks on.")
    done, _ = await _turn("conv-wire-kept", "hello")
    request = _request(llm_mock, "director")
    assert "* stage_note (single value)" in request and "* plot_twist (single value)" in request
    assert "Stage-Note" not in request and "Plot-Twist" not in request
    assert done["extra_fields"] == {"Stage-Note": "Rain.", "Plot-Twist": "A stranger arrives."}
    assert "Rain." in done["injection_block"]


async def test_only_resting_fields_are_named_unavailable(client, db, llm_mock):
    await _start(client, "conv-wire-rest")
    await _fragment(client, "Stage-Note", "Weather")
    await _fragment(client, "Plot-Twist", "Surprise", cooldown_turns=2)
    llm_mock.enqueue_director(_direct(moods=[], stage_note="Rain.", plot_twist="A stranger arrives."))
    llm_mock.enqueue_writer("She walks on.")
    await _turn("conv-wire-rest", "hello")
    llm_mock.enqueue_director(_direct(moods=[], stage_note="Fog rolls in.", plot_twist="ignored"))
    llm_mock.enqueue_writer("She waits.")
    done, _ = await _turn("conv-wire-rest", "again")
    request = _request(llm_mock, "director")
    line = next((ln for ln in request.split("\n") if ln.startswith("Interactive fields unavailable this turn")), "")
    assert {name.strip() for name in line.partition(":")[2].split(",")} == {"plot_twist"}, line
    assert done["extra_fields"] == {"Stage-Note": "Fog rolls in."}


async def test_the_tools_own_keys_are_read_in_another_spelling(client, db, llm_mock):
    await _start(client, "conv-wire-own")
    await _fragment(client, "Stage-Note", "Weather")
    mood = {"id": "slow-burn", "label": "Slow burn", "description": "A patient scene.", "prompt_text": "Write slowly."}
    assert (await client.post("/api/fragments", json=mood)).status_code == 200
    llm_mock.enqueue_director(_direct(Moods=["slow_burn"], stageNote="Fog."))
    llm_mock.enqueue_writer("She waits.")
    done, _ = await _turn("conv-wire-own", "hello")
    assert "[slow_burn]" in _request(llm_mock, "director")
    assert done["active_moods"] == ["slow-burn"]
    assert done["extra_fields"] == {"Stage-Note": "Fog."}


async def test_retire_is_read_in_another_spelling(client, db, llm_mock):
    cid = "conv-wire-retire"
    await _start(client, cid)
    await _fragment(client, "Open-Threads", "Threads", field_type="state", state_mode="entries", state_update="after_reply",
                    state_inject="both")
    added = await client.post(f"/api/conversations/{cid}/state", json={"fragment_id": "Open-Threads", "op": "add", "text": "The key is missing."})
    assert added.status_code == 200, added.text
    llm_mock.enqueue_writer("She finds the key.")
    llm_mock.enqueue_state(_state_call(Retire=["e1"], open_threads=["The door is locked."]))
    _, events = await _turn(cid, "hello")
    request = _request(llm_mock, "state")
    assert "(parameter: open_threads)" in request and "[e1] The key is missing." in request and "Open-Threads" not in request
    rejected = [r for event in events if event.get("event") == "state" for r in event["data"]["rejected"]]
    assert rejected == []
    path = await dbmod.get_messages(cid)
    view = await dbmod.fold_path_state(cid, [m["id"] for m in path])
    assert [entry.text for entry in view.active("Open-Threads")] == ["The door is locked."]


_DECISION = {
    "decision_type": "noul", "decision_placement": "before_director",
    "decision_state_template": "{{last_message}}", "decision_instructions": "Does it hold?",
    "decision_criteria": {"true": "It holds.", "false": "It fails."},
    "decision_outputs": {"true": "It held.", "false": "It failed."},
    "decision_resolution": "threshold", "decision_threshold": 0.5,
}
_LIST = {"state_mode": "entries", "state_update": "after_reply", "state_inject": "both"}
# One sentinel per fragment type. A type added upstream has to be placed here deliberately, which is the moment to ask whether
# a tool is keyed by its ids.
_KINDS: dict[str, dict] = {
    "string": {},
    "array": {},
    # Its tools are fixed: the fragment's id names no parameter.
    "agents": {},
    "state": _LIST,
    "feedback": {},
    "post_processing": {},
    "decision": _DECISION,
}


async def test_exactly_three_tools_are_keyed_by_fragment_ids(client, db):
    assert set(typing.get_args(InteractiveFragmentCreate.model_fields["field_type"].annotation)) == set(_KINDS)
    await _start(client, "conv-wire-guard")
    for kind, extra in _KINDS.items():
        await _fragment(client, f"Zz-{kind.title()}", "Sentinel", field_type=kind, **extra)
    await _fragment(client, "Zz-Value", "Sentinel", field_type="state", state_mode="value", state_update="before_writer",
                    state_inject="both")
    rows = [row for row in await dbmod.get_interactive_fragments() if row.get("enabled", True)]
    overrides, _ = build_writer_tools_blob(await dbmod.get_settings(), rows, {"direct_scene": True}, grouped=True)
    keyed = {
        name: sorted(prop for prop in schema["function"]["parameters"]["properties"] if fold_key(prop).startswith("zz"))
        for name, schema in overrides.items()
    }
    assert {name: props for name, props in keyed.items() if props} == {
        "direct_scene": ["zz_array", "zz_string", "zz_value"],
        "give_feedback": ["zz_feedback"],
        "update_state": ["zz_state"],
    }
    blob = json.dumps(overrides)
    assert "Zz-" not in blob and "What the sentinel is." not in blob


async def test_one_call_per_fragment_keeps_a_renamed_field(client, db, llm_mock):
    await _start(client, "conv-wire-step")
    assert (await client.put("/api/settings", json={"director_individual_fragments": True})).status_code == 200
    await _fragment(client, "Stage-Note", "Weather")
    llm_mock.enqueue_director(_direct(stage_note="Rain.", moods=["tense"]))
    llm_mock.enqueue_director(_direct(moods=["tense"], stage_note="ignored"))
    llm_mock.enqueue_writer("She walks on.")
    done, _ = await _turn("conv-wire-step", "hello")
    calls = [c for c in llm_mock.captured if c["pass"] == "director"]
    assert len(calls) == 2
    first = calls[0]["messages"][-1]["content"]
    assert "Fill ONLY the 'stage_note' parameter." in first and "Stage-Note" not in first
    assert done["extra_fields"] == {"Stage-Note": "Rain."}
    assert done["active_moods"] == ["tense"]
    assert [list(call["arguments"]) for call in done["tool_calls"]] == [["Stage-Note"], ["moods"]]

