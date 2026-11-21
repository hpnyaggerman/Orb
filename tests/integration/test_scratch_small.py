"""Scratch checks designed around three small fixes: the endpoint name, the cap setting, Hide all and Show all."""

import backend.database as dbmod


async def test_a_name_is_stored_and_returned_and_create_takes_none(client, db):
    created = await client.post("/api/endpoints", json={"url": "http://a.test/v1", "name": "Ignored"})
    eid = created.json()["id"]
    assert created.json()["name"] == ""
    renamed = await client.put(f"/api/endpoints/{eid}", json={"name": "Remote"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Remote" and "api_key" not in renamed.json()
    listed = (await client.get("/api/endpoints?kind=chat")).json()
    assert [e["name"] for e in listed if e["id"] == eid] == ["Remote"]


async def test_the_cap_is_positive_or_off(client, db):
    assert (await client.put("/api/settings", json={"state_entry_cap": 20})).status_code == 200
    assert (await client.put("/api/settings", json={"state_entry_cap": 0})).status_code == 422
    off = await client.put("/api/settings", json={"state_entry_cap": None})
    assert off.status_code == 200, off.text
    assert (await client.get("/api/settings")).json()["state_entry_cap"] is None


async def _list_with_a_leaf(client, cid):
    await dbmod.create_conversation(cid, "state", "Bot", "a scenario")
    leaf, _ = await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    payload = {"id": "threads", "label": "Threads", "description": "d", "field_type": "state", "state_mode": "entries",
               "state_update": "manual", "state_inject": "both", "injection_label": "Threads"}
    assert (await client.post("/api/interactive-fragments", json=payload)).status_code == 200
    return leaf


async def test_cap_off_admits_a_thirteenth_entry_and_cap_on_refuses_it(client, db):
    await _list_with_a_leaf(client, "conv-cap")
    for i in range(12):
        assert (await client.post("/api/conversations/conv-cap/state", json={"fragment_id": "threads", "op": "add", "text": f"entry {i}"})).status_code == 200
    full = await client.post("/api/conversations/conv-cap/state", json={"fragment_id": "threads", "op": "add", "text": "thirteenth"})
    assert full.status_code == 422
    assert (await client.put("/api/settings", json={"state_entry_cap": None})).status_code == 200
    ok = await client.post("/api/conversations/conv-cap/state", json={"fragment_id": "threads", "op": "add", "text": "thirteenth"})
    assert ok.status_code == 200, ok.text


async def test_hide_all_then_show_all_leaves_nothing_stored_for_them(client, db):
    leaf = await _list_with_a_leaf(client, "conv-hide")
    for text in ("one", "two", "three"):
        await client.post("/api/conversations/conv-hide/state", json={"fragment_id": "threads", "op": "add", "text": text})
    hidden = await client.post("/api/conversations/conv-hide/state", json={"fragment_id": "threads", "op": "hide_all"})
    assert hidden.status_code == 200, hidden.text
    rows = await db.all("SELECT op FROM fragment_state_events WHERE message_id = ? ORDER BY id", (leaf,))
    assert sorted(r["op"] for r in rows) == ["add"] * 3 + ["hide_director"] * 3 + ["hide_writer"] * 3
    view = await dbmod.fold_path_state("conv-hide", [leaf])
    assert all(entry.hidden_director and entry.hidden_writer for entry in view.active("threads"))
    shown = await client.post("/api/conversations/conv-hide/state", json={"fragment_id": "threads", "op": "show_all"})
    assert shown.status_code == 200
    rows = await db.all("SELECT op FROM fragment_state_events WHERE message_id = ? ORDER BY id", (leaf,))
    assert [r["op"] for r in rows] == ["add", "add", "add"]
