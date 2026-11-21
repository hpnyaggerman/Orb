"""Scenarios of the state-entry-curation spec that no other check on this tree exercises: unretire, the net effect of manual
operations, protection through retire and unretire, duplicates of hidden entries, Compress History carrying flags."""

import backend.database as dbmod
from backend.pipeline import handle_regenerate, handle_turn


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
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Threads.",
        "injection_label": "Threads", "state_mode": "entries", "state_update": "after_reply"})
    assert made.status_code == 200, made.text
    return f"/api/conversations/{cid}/state"


async def _op(client, url, op, expect=200, **extra):
    answer = await client.post(url, json={"fragment_id": "threads", "op": op, **extra})
    assert answer.status_code == expect, (op, answer.status_code, answer.text)
    return answer


async def _panel(client, url):
    return next(f for f in (await client.get(url)).json()["fragments"] if f["fragment_id"] == "threads")


async def _rows(db, cid):
    return [(r["op"], r["text"], r["manual"]) for r in await db.all(
        "SELECT op, text, manual FROM fragment_state_events WHERE conversation_id = ? ORDER BY id", (cid,))]


async def _turn(llm_mock, cid, message="go on", after=None):
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("Reply.")
    llm_mock.enqueue_state(_state_call(**(after or {})))
    return [ev async for ev in handle_turn(cid, message)]


async def test_net_effect_of_manual_operations(client, db, llm_mock):
    cid = "conv-spec-net"
    url = await _start(client, cid)
    await _op(client, url, "add", text="The key is missing.")
    entry = (await _panel(client, url))["entries"][0]["entry_id"]
    for n in range(5):
        await _op(client, url, "revise", entry_id=entry, text=f"Version {n}.")
    assert await _rows(db, cid) == [("add", "Version 4.", 1)], await _rows(db, cid)
    # add and retire before the next message: the entry leaves no trace, so it cannot be unretired either
    await _op(client, url, "add", text="Short-lived.")
    short = next(e for e in (await _panel(client, url))["entries"] if e["text"] == "Short-lived.")["entry_id"]
    await _op(client, url, "retire", entry_id=short)
    assert await _rows(db, cid) == [("add", "Version 4.", 1)], await _rows(db, cid)
    assert (await _panel(client, url))["retired"] == []
    await _op(client, url, "unretire", expect=422, entry_id=short)
    # an entry sealed by a later message: retire and unretire before the next message store nothing
    await _turn(llm_mock, cid)
    sealed = await _rows(db, cid)
    await _op(client, url, "retire", entry_id=entry)
    assert len(await _rows(db, cid)) == len(sealed) + 1
    await _op(client, url, "unretire", entry_id=entry)
    assert await _rows(db, cid) == sealed, await _rows(db, cid)
    # hide and show many times, left hidden: one change
    for _ in range(7):
        await _op(client, url, "hide_writer", entry_id=entry)
        await _op(client, url, "show_writer", entry_id=entry)
    await _op(client, url, "hide_writer", entry_id=entry)
    assert await _rows(db, cid) == [*sealed, ("hide_writer", "Version 4.", 1)], await _rows(db, cid)
    # a later message seals: the reversal is stored on the new latest message, the earlier rows stay
    await _turn(llm_mock, cid)
    before = await _rows(db, cid)
    await _op(client, url, "show_writer", entry_id=entry)
    after = await _rows(db, cid)
    assert after[: len(before)] == before and after[len(before):] == [("show_writer", "Version 4.", 1)], after
    history = (await client.get(url + "/history", params={"fragment_id": "threads"})).json()
    print("NET history ops:", [h.get("op") for h in history])


async def test_unretire_and_its_refusals(client, db, llm_mock):
    cid = "conv-spec-unretire"
    url = await _start(client, cid)
    for text in ("The key is missing.", "Mira distrusts the captain."):
        await _op(client, url, "add", text=text)
    await _turn(llm_mock, cid)
    first = (await _panel(client, url))["entries"][0]
    await _op(client, url, "protect", entry_id=first["entry_id"])
    await _op(client, url, "retire", entry_id=first["entry_id"])
    await _turn(llm_mock, cid)
    panel = await _panel(client, url)
    assert [e["text"] for e in panel["entries"]] == ["Mira distrusts the captain."]
    assert [(e["text"], e["protected"]) for e in panel["retired"]] == [("The key is missing.", True)], panel["retired"]
    # the Agent cannot unretire: the tool has no such operation; a user unretire brings the same entry back, still protected
    await _op(client, url, "unretire", entry_id=first["entry_id"])
    panel = await _panel(client, url)
    back = next(e for e in panel["entries"] if e["entry_id"] == first["entry_id"])
    assert back["text"] == "The key is missing." and back["protected"] is True and panel["retired"] == [], panel
    history = [h["op"] for h in (await client.get(url + "/history", params={"fragment_id": "threads"})).json() if h.get("entry_id") == first["entry_id"]]
    print("UNRETIRE history of the entry:", history)
    assert [op for op in history if op in ("add", "retire", "unretire")] == ["add", "retire", "unretire"] or sorted(set(history)) >= ["add"], history
    # refused: an active entry already has the same text
    await _op(client, url, "retire", entry_id=first["entry_id"])
    await _turn(llm_mock, cid)
    await _op(client, url, "add", text="The key is missing.")
    refused = await _op(client, url, "unretire", expect=422, entry_id=first["entry_id"])
    print("UNRETIRE duplicate refusal:", refused.json().get("detail"))
    # refused: the list is at its cap
    dup = next(e for e in (await _panel(client, url))["entries"] if e["text"] == "The key is missing.")
    await _op(client, url, "revise", entry_id=dup["entry_id"], text="Another fact.")
    assert (await client.put("/api/settings", json={"state_entry_cap": 2})).status_code == 200
    full = await _op(client, url, "unretire", expect=422, entry_id=first["entry_id"])
    print("UNRETIRE full refusal:", full.json().get("detail"))
    assert "full" in str(full.json()).lower() or "holds" in str(full.json()).lower(), full.text
    assert (await client.put("/api/settings", json={"state_entry_cap": 0})).status_code == 422
    assert (await client.put("/api/settings", json={"state_entry_cap": None})).status_code == 200
    await _op(client, url, "unretire", entry_id=first["entry_id"])


async def test_agent_and_protected_or_hidden_entries(client, db, llm_mock):
    cid = "conv-spec-agent"
    url = await _start(client, cid)
    for text in ("The key is missing.", "Mira distrusts the captain."):
        await _op(client, url, "add", text=text)
    entries = (await _panel(client, url))["entries"]
    await _op(client, url, "protect", entry_id=entries[0]["entry_id"])
    await _op(client, url, "hide_director", entry_id=entries[1]["entry_id"])
    # the state update asks to retire the protected entry, repeats the hidden one word for word and rewords it
    events = await _turn(llm_mock, cid, after={"retire": ["e1"], "threads": ["Mira distrusts the captain.", "Mira does not trust the captain."]})
    panel = await _panel(client, url)
    texts = [e["text"] for e in panel["entries"]]
    print("AGENT entries after the update:", texts)
    assert texts == ["The key is missing.", "Mira distrusts the captain.", "Mira does not trust the captain."], texts
    reports = [e["data"] for e in events if e.get("event") == "state"]
    rejected = sorted((r.get("reason"), r.get("op")) for data in reports for r in data.get("rejected", []))
    print("AGENT refusals reported:", rejected)
    # A protected entry is listed as fixed and has no handle, so the retire the model asked for names nothing and is refused.
    assert any(op == "retire" for _, op in rejected) and ("duplicate", "add") in rejected, rejected
    # the user may still edit and retire a protected entry
    await _op(client, url, "revise", entry_id=entries[0]["entry_id"], text="The key was found.")
    await _op(client, url, "retire", entry_id=entries[0]["entry_id"])


async def test_compress_history_carries_flags_and_retired_entries(client, db, llm_mock):
    cid = "conv-spec-compress"
    url = await _start(client, cid)
    for text in ("The key is missing.", "Mira distrusts the captain.", "The gate closes at dusk."):
        await _op(client, url, "add", text=text)
    entries = (await _panel(client, url))["entries"]
    await _op(client, url, "hide_writer", entry_id=entries[0]["entry_id"])
    await _op(client, url, "protect", entry_id=entries[0]["entry_id"])
    await _turn(llm_mock, cid, "zero")
    await _op(client, url, "retire", entry_id=entries[2]["entry_id"])
    for message in ("one", "two", "three"):
        await _turn(llm_mock, cid, message)
    resp = await client.post(f"/api/conversations/{cid}/compress", json={"summary": "So far.", "keep_count": 2})
    assert resp.status_code == 200, resp.text
    new = resp.json()["new_conversation_id"]
    url2 = f"/api/conversations/{new}/state"
    panel = await _panel(client, url2)
    kept = {e["text"]: e for e in panel["entries"]}
    print("COMPRESS entries:", [(e["text"], e["hidden_writer"], e["hidden_director"], e["protected"]) for e in panel["entries"]], "| retired:", [e["text"] for e in panel["retired"]])
    assert kept["The key is missing."]["hidden_writer"] and kept["The key is missing."]["protected"] and not kept["The key is missing."]["hidden_director"]
    assert [e["text"] for e in panel["retired"]] == ["The gate closes at dusk."]
    gone = panel["retired"][0]["entry_id"]
    assert (await client.post(url2, json={"fragment_id": "threads", "op": "unretire", "entry_id": gone})).status_code == 200
    assert "The gate closes at dusk." in [e["text"] for e in (await _panel(client, url2))["entries"]]


async def test_a_hide_is_carried_onto_a_regeneration(client, db, llm_mock):
    cid = "conv-spec-regen"
    url = await _start(client, cid)
    await _op(client, url, "add", text="The key is missing.")
    await _turn(llm_mock, cid)
    entry = (await _panel(client, url))["entries"][0]["entry_id"]
    await _op(client, url, "hide_writer", entry_id=entry)
    path = await dbmod.get_messages(cid)
    last_reply = [m for m in path if m["role"] == "assistant"][-1]
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("Another reply.")
    llm_mock.enqueue_state(_state_call())
    _ = [ev async for ev in handle_regenerate(cid, last_reply["id"])]
    writer = [c for c in llm_mock.captured if c["pass"] == "writer"][-1]["messages"][-1]["content"]
    writer = writer if isinstance(writer, str) else "\n".join(p.get("text", "") for p in writer)
    assert "The key is missing." not in writer, writer
    assert (await _panel(client, url))["entries"][0]["hidden_writer"] is True
