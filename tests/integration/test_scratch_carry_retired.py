"""A regeneration carries what the user did to a retired entry on the replaced reply: an unretire and a protect.

Upstream carries a user change only to an entry that is active on the parent branch; the fold's carry also reaches retired ones.
"""

import backend.database as dbmod
from backend.pipeline import handle_regenerate, handle_turn

TEXT = "The key is missing."


def _state_call(**args):
    return [{"type": "function", "function": {"name": "update_state", "arguments": args}}]


def _direct():
    return [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": []}}}]


async def _start(client, cid):
    await dbmod.create_conversation(cid, "spec", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    made = await client.post(
        "/api/interactive-fragments",
        json={
            "field_type": "state",
            "state_inject": "both",
            "id": "threads",
            "label": "Threads",
            "description": "Threads.",
            "injection_label": "Threads",
            "state_mode": "entries",
            "state_update": "after_reply",
        },
    )
    assert made.status_code == 200, made.text
    return f"/api/conversations/{cid}/state"


async def _op(client, url, op, **extra):
    answer = await client.post(url, json={"fragment_id": "threads", "op": op, **extra})
    assert answer.status_code == 200, (op, answer.status_code, answer.text)


async def _panel(client, url):
    return next(f for f in (await client.get(url)).json()["fragments"] if f["fragment_id"] == "threads")


def _queue(llm_mock, reply):
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer(reply)
    llm_mock.enqueue_state(_state_call())


async def _turn(llm_mock, cid):
    _queue(llm_mock, "Reply.")
    return [ev async for ev in handle_turn(cid, "go on")]


async def _regenerate(llm_mock, cid):
    last_reply = [m for m in await dbmod.get_messages(cid) if m["role"] == "assistant"][-1]
    _queue(llm_mock, "Another reply.")
    _ = [ev async for ev in handle_regenerate(cid, last_reply["id"])]
    writer = [c for c in llm_mock.captured if c["pass"] == "writer"][-1]["messages"][-1]["content"]
    return writer if isinstance(writer, str) else "\n".join(part.get("text", "") for part in writer)


async def _retired_entry(client, llm_mock, cid):
    """An entry recorded, then retired by the user, each sealed by a later reply."""
    url = await _start(client, cid)
    await _op(client, url, "add", text=TEXT)
    await _turn(llm_mock, cid)
    entry = (await _panel(client, url))["entries"][0]["entry_id"]
    await _op(client, url, "retire", entry_id=entry)
    await _turn(llm_mock, cid)
    panel = await _panel(client, url)
    assert panel["entries"] == [] and [e["text"] for e in panel["retired"]] == [TEXT], panel
    return url, entry


async def test_an_unretire_made_on_the_latest_reply_survives_its_regeneration(client, db, llm_mock):
    cid = "conv-carry-unretire"
    url, entry = await _retired_entry(client, llm_mock, cid)
    await _op(client, url, "unretire", entry_id=entry)
    assert [e["entry_id"] for e in (await _panel(client, url))["entries"]] == [entry]
    writer = await _regenerate(llm_mock, cid)
    panel = await _panel(client, url)
    assert [e["entry_id"] for e in panel["entries"]] == [entry] and panel["retired"] == [], panel
    assert TEXT in writer, writer


async def test_a_protect_of_a_retired_entry_survives_a_regeneration(client, db, llm_mock):
    cid = "conv-carry-protect"
    url, entry = await _retired_entry(client, llm_mock, cid)
    await _op(client, url, "protect", entry_id=entry)
    assert (await _panel(client, url))["retired"][0]["protected"] is True
    await _regenerate(llm_mock, cid)
    panel = await _panel(client, url)
    assert [(e["entry_id"], e["protected"]) for e in panel["retired"]] == [(entry, True)], panel


async def test_history_of_an_unretired_entry_reads_added_retired_unretired(client, db, llm_mock):
    cid = "conv-carry-history"
    url, entry = await _retired_entry(client, llm_mock, cid)
    await _op(client, url, "unretire", entry_id=entry)
    panel = await _panel(client, url)
    assert [(e["entry_id"], e["text"]) for e in panel["entries"]] == [(entry, TEXT)] and panel["retired"] == [], panel
    history = (await client.get(url + "/history", params={"fragment_id": "threads"})).json()
    # Newest first.
    assert [h["op"] for h in history if h["entry_id"] == entry] == ["unretire", "retire", "add"], history
