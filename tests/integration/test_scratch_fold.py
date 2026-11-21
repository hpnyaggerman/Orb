"""Scratch checks designed around the id rule at creation."""

F = {"label": "X", "description": "d", "field_type": "string", "injection_label": "X"}
M = {"label": "X", "description": "d", "prompt_text": "p"}


async def test_reserved_names_in_any_spelling_and_variants_of_existing_ids_are_refused(client, db):
    for fid in ("Retire", "speakingplan", "MOODS", "speaking-plan"):
        r = await client.post("/api/interactive-fragments", json={**F, "id": fid})
        assert r.status_code == 400, (fid, r.status_code)
    assert (await client.post("/api/interactive-fragments", json={**F, "id": "plot-twist"})).status_code == 200
    r = await client.post("/api/interactive-fragments", json={**F, "id": "Plot_Twist"})
    assert r.status_code == 400 and "plot-twist" in r.json()["detail"]
    seeded = await client.post("/api/interactive-fragments", json={**F, "id": "next-event"})
    assert seeded.status_code == 400 and "next_event" in seeded.json()["detail"]
    assert (await client.post("/api/fragments", json={**M, "id": "slow-burn"})).status_code == 200
    r = await client.post("/api/fragments", json={**M, "id": "SlowBurn"})
    assert r.status_code == 400 and "slow-burn" in r.json()["detail"]
    assert (await client.post("/api/fragments", json={**M, "id": "retire"})).status_code == 200
