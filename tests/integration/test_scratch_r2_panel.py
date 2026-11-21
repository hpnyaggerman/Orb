"""Round 2, T7: what the State tab's payload carries for the new controls, and that its existing keys keep their meaning."""

import backend.database as dbmod
from backend.pipeline import handle_turn


async def test_panel_payload(client, db, llm_mock):
    cid = "conv-panel"
    await dbmod.create_conversation(cid, "panel", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    made = await client.post("/api/interactive-fragments", json={
        "field_type": "state", "state_inject": "both", "id": "threads", "label": "Threads", "description": "Threads.",
        "injection_label": "Threads", "state_mode": "entries", "state_update": "manual"})
    assert made.status_code == 200, made.text
    url = f"/api/conversations/{cid}/state"

    async def op(name, **extra):
        answer = await client.post(url, json={"fragment_id": "threads", "op": name, **extra})
        assert answer.status_code == 200, answer.text

    for text in ("The key is missing.", "Mira distrusts the captain.", "The gate closes at dusk."):
        await op("add", text=text)
    path = await dbmod.get_messages(cid)
    ids = [e.entry_id for e in (await dbmod.fold_path_state(cid, [m["id"] for m in path])).active("threads")]
    await op("hide_director", entry_id=ids[0])
    await op("protect", entry_id=ids[1])
    # A later message seals the draft: retiring on the same message would leave no trace of an entry added there.
    llm_mock.enqueue_writer("Reply.")
    _ = [ev async for ev in handle_turn(cid, "go on")]
    await op("retire", entry_id=ids[2])
    panel = (await client.get(url)).json()
    threads = next(f for f in panel["fragments"] if f["fragment_id"] == "threads")
    print("PANEL entry keys:", sorted(threads["entries"][0]))
    print("PANEL active:", [(e["text"], e["hidden_director"], e["hidden_writer"], e["protected"], e["turn_index"], e["first_turn"]) for e in threads["entries"]])
    print("PANEL retired:", [(e["text"], e["protected"]) for e in threads["retired"]])
    print("PANEL full, limits:", threads["full"], panel["limits"])
    await client.put("/api/settings", json={"state_entry_cap": 2})
    panel = (await client.get(url)).json()
    print("PANEL with the cap at 2:", next(f for f in panel["fragments"] if f["fragment_id"] == "threads")["full"], panel["limits"])
    await client.put("/api/settings", json={"state_entry_cap": None})
    panel = (await client.get(url)).json()
    print("PANEL with the cap off:", next(f for f in panel["fragments"] if f["fragment_id"] == "threads")["full"], panel["limits"])
    assert [e["text"] for e in threads["entries"]] == ["The key is missing.", "Mira distrusts the captain."]
    assert [e["text"] for e in threads["retired"]] == ["The gate closes at dusk."]
