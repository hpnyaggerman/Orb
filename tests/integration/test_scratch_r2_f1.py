"""Round 2, lead F1: does an entry hidden from the Director alone reach the after-reply Agent calls through the replayed Writer request?"""

import pytest

import backend.database as dbmod
from backend.pipeline import handle_turn

COMBOS = {"hidden from Director": ["hide_director"], "hidden from both": ["hide_director", "hide_writer"]}


def _direct(**args):
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": [], **args}}}]


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _texts(call):
    out = []
    for message in call["messages"]:
        content = message["content"]
        out.append((message["role"], content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)))
    return out


async def _start(client, cid, **fragment):
    await dbmod.create_conversation(cid, "toggles", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    created = await client.post("/api/interactive-fragments", json={"field_type": "state", "state_inject": "both", **fragment})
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
async def test_list_entry_in_the_after_reply_state_update(client, db, llm_mock, combo):
    cid = "conv-r2f1-" + combo.replace(" ", "-")
    url = await _start(client, cid, id="threads", label="Threads", description="Unresolved plot threads.",
                       injection_label="Threads", state_mode="entries", state_update="after_reply")
    for text in ("The key is missing.", "Mira distrusts the captain."):
        await _op(client, url, "threads", "add", text=text)
    first = (await _entries(cid, "threads"))[0].entry_id
    for op in COMBOS[combo]:
        await _op(client, url, "threads", op, entry_id=first)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She searches the deck.")
    llm_mock.enqueue_state(_state_call())
    _ = [ev async for ev in handle_turn(cid, "hello")]
    print(f"F1 [{combo}] passes captured:", [c["pass"] for c in llm_mock.captured])
    for call in llm_mock.captured:
        texts = _texts(call)
        hits = [(i, role) for i, (role, text) in enumerate(texts) if "The key is missing." in text]
        print(f"F1 [{combo}] pass={call['pass']} messages={len(texts)} roles={[r for r, _ in texts][-4:]} key entry found in messages: {hits}")
        for i, role in hits:
            text = texts[i][1]
            at = text.index("The key is missing.")
            print(f"F1 [{combo}]   pass={call['pass']} message {i} ({role}) context: {text[max(0, at - 160):at + 40]!r}")
        if call["pass"] == "state":
            last = texts[-1][1]
            print(f"F1 [{combo}]   state request says hidden note: {'hidden from you on purpose' in last}")


async def test_value_kept_after_reply_hidden_from_director_only(client, db, llm_mock):
    cid = "conv-r2f1-value"
    url = await _start(client, cid, id="mood_of_crew", label="Crew mood", description="How the crew feels.",
                       injection_label="Crew mood", state_mode="value", state_update="after_reply")
    await _op(client, url, "mood_of_crew", "set", text="Uneasy")
    entry = (await _entries(cid, "mood_of_crew"))[0].entry_id
    await _op(client, url, "mood_of_crew", "hide_director", entry_id=entry)
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("The crew mutters.")
    llm_mock.enqueue_state(_state_call())
    _ = [ev async for ev in handle_turn(cid, "hello")]
    for call in llm_mock.captured:
        texts = _texts(call)
        hits = [(i, role) for i, (role, text) in enumerate(texts) if "Uneasy" in text]
        print(f"F1 [value] pass={call['pass']} messages={len(texts)} value found in messages: {hits}")
        for i, role in hits:
            text = texts[i][1]
            at = text.index("Uneasy")
            print(f"F1 [value]   pass={call['pass']} message {i} ({role}) context: {text[max(0, at - 120):at + 20]!r}")
        if call["pass"] == "state":
            print("F1 [value]   state request line:", [line for line in texts[-1][1].split("\n") if "Current value" in line])
