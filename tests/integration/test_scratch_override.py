"""Scratch checks for the fragment override's write path."""

BASE = {
    "id": "pacing",
    "label": "Pacing",
    "description": "Scene pacing.",
    "field_type": "string",
    "required": False,
    "enabled": True,
    "injection_label": "Pacing",
}


async def _endpoint(client, kind="chat"):
    r = await client.post("/api/endpoints", json={"url": "http://profile.test/v1", "kind": kind})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def test_profile_is_stored_and_cleared_by_null(client, db):
    eid = await _endpoint(client)
    r = await client.post("/api/interactive-fragments", json={**BASE, "profile_endpoint_id": eid})
    assert r.status_code == 200 and r.json()["profile_endpoint_id"] == eid
    r = await client.put("/api/interactive-fragments/pacing", json={"profile_endpoint_id": None})
    assert r.status_code == 200 and r.json()["profile_endpoint_id"] is None


async def test_unknown_profile_is_a_404(client, db):
    await client.post("/api/interactive-fragments", json=BASE)
    r = await client.put("/api/interactive-fragments/pacing", json={"profile_endpoint_id": 99999})
    assert r.status_code == 404, (r.status_code, r.text)
    r = await client.post("/api/interactive-fragments", json={**BASE, "id": "other", "profile_endpoint_id": 99999})
    assert r.status_code == 404, (r.status_code, r.text)


async def test_judge_endpoint_is_stored_and_has_no_agent_settings(client, db):
    jid = await _endpoint(client, "judge")
    r = await client.post("/api/interactive-fragments", json={**BASE, "profile_endpoint_id": jid})
    assert r.status_code == 200 and r.json()["profile_endpoint_id"] == jid
    assert (await client.get(f"/api/endpoints/{jid}/models")).json() == []


async def test_type_change_clears_and_other_types_discard(client, db):
    eid = await _endpoint(client)
    await client.post("/api/interactive-fragments", json={**BASE, "profile_endpoint_id": eid})
    r = await client.put("/api/interactive-fragments/pacing", json={"field_type": "feedback"})
    assert r.json()["profile_endpoint_id"] is None
    r = await client.put("/api/interactive-fragments/pacing", json={"profile_endpoint_id": eid})
    assert r.json()["profile_endpoint_id"] is None
    r = await client.post(
        "/api/interactive-fragments", json={**BASE, "id": "fb", "field_type": "feedback", "profile_endpoint_id": eid}
    )
    assert r.status_code == 200 and r.json()["profile_endpoint_id"] is None


async def test_deleting_the_profile_clears_the_reference(client, db):
    eid = await _endpoint(client)
    await client.post("/api/interactive-fragments", json={**BASE, "profile_endpoint_id": eid})
    await client.delete(f"/api/endpoints/{eid}")
    row = await db.one("SELECT profile_endpoint_id FROM interactive_fragments WHERE id = 'pacing'")
    assert row["profile_endpoint_id"] is None
