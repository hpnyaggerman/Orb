"""A protected value the Director fills: where the Director reads it in each mode, and that no call changes it."""

import pytest

import backend.database as dbmod
from backend.pipeline import handle_turn


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _text(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append(content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content))
    return "\n".join(out)


async def _values(cid, fragment_id):
    path = await dbmod.get_messages(cid)
    view = await dbmod.fold_path_state(cid, [m["id"] for m in path])
    return [entry.text for entry in view.active(fragment_id)]


@pytest.mark.parametrize("per_fragment", [0, 1])
@pytest.mark.parametrize("inject", ["both", "writer"])
async def test_protected_value_the_director_fills(client, db, llm_mock, per_fragment, inject):
    cid = f"conv-u4-{per_fragment}-{inject}"
    await dbmod.create_conversation(cid, "u4", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True},
                                            "director_individual_fragments": per_fragment})
    for fid, label in (("place", "Place"), ("weather", "Weather")):
        made = await client.post("/api/interactive-fragments", json={
            "field_type": "state", "state_inject": inject, "id": fid, "label": label, "description": f"The {fid}.",
            "injection_label": label, "state_mode": "value", "state_update": "before_writer"})
        assert made.status_code == 200, made.text
    url = f"/api/conversations/{cid}/state"
    for fid, text in (("place", "Docks"), ("weather", "Rain")):
        assert (await client.post(url, json={"fragment_id": fid, "op": "set", "text": text})).status_code == 200
    path = await dbmod.get_messages(cid)
    entry = (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("place")[0].entry_id
    assert (await client.post(url, json={"fragment_id": "place", "op": "protect", "entry_id": entry})).status_code == 200
    # Every Director reply tries to change both fields.
    for _ in range(4):
        llm_mock.enqueue_director(_direct(place="Harbor", weather="Fog"))
    llm_mock.enqueue_writer("She walks on.")
    _ = [ev async for ev in handle_turn(cid, "hello")]
    director = [_text(c) for c in llm_mock.captured if c["pass"] == "director"]
    writer = [_text(c) for c in llm_mock.captured if c["pass"] == "writer"]

    # No call changes the protected value; the other field is filled as usual; the Writer reads the protected value.
    assert await _values(cid, "place") == ["Docks"]
    assert await _values(cid, "weather") == ["Fog"]
    assert "Place: Docks" in writer[0]
    if per_fragment:
        # One call for the other field and one for the moods; none for the protected field.
        assert len(director) == 2
        assert not any("Fill ONLY the 'place' parameter" in text for text in director)
        # The Director reads the value where the fragment's Inject setting sends it: in its state block, or nowhere.
        assert ["Place: Docks" in text for text in director] == [inject == "both"] * 2
    else:
        assert len(director) == 1
        assert "* place: Docks" in director[0]
        assert "Interactive fields unavailable this turn (leave empty): place" in director[0]
        assert ("Place: Docks" in director[0]) == (inject == "both")
