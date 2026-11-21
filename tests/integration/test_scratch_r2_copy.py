"""Round 2, T6 (backend): copying a profile."""

from backend.database.connection import get_db


async def test_copy_mirrors_the_source(client, db):
    made = await client.post("/api/endpoints", json={"url": "http://one.local/v1", "api_key": "secret"})
    source = made.json()
    await client.put(f"/api/models/{source['active_model_config_id']}", json={"model_name": "big-model", "temperature": 0.3})
    copied = await client.post(f"/api/endpoints/{source['id']}/copy", json={"name": "Second"})
    assert copied.status_code == 200, copied.text
    copy = copied.json()
    configs = (await client.get(f"/api/endpoints/{copy['id']}/models")).json()
    print("COPY row:", {k: copy.get(k) for k in ("name", "url", "kind", "completion_mode", "proxy")}, "key shown:", "api_key" in copy and copy["api_key"])
    print("COPY configs:", [(c["role"], c["model_name"], c["temperature"]) for c in configs], "pointers set:", copy["active_model_config_id"] in [c["id"] for c in configs], copy["agent_active_model_config_id"] in [c["id"] for c in configs])
    assert copy["id"] != source["id"] and copy["name"] == "Second" and copy["url"] == source["url"]
    assert sorted((c["role"], c["model_name"]) for c in configs) == [("agent", "default"), ("writer", "big-model")]
    # A lane the source holds no settings for has none on the copy.
    async with get_db() as conn:
        await conn.execute("UPDATE endpoints SET agent_active_model_config_id = NULL WHERE id = ?", (source["id"],))
        await conn.commit()
    lean = (await client.post(f"/api/endpoints/{source['id']}/copy", json={"name": "Third"})).json()
    lean_configs = (await client.get(f"/api/endpoints/{lean['id']}/models")).json()
    print("COPY of a source without Agent settings:", [(c["role"], c["model_name"]) for c in lean_configs], "agent pointer:", lean["agent_active_model_config_id"])
    assert [(c["role"]) for c in lean_configs] == ["writer"] and lean["agent_active_model_config_id"] is None
    assert (await client.post("/api/endpoints/99999/copy", json={"name": "x"})).status_code == 404
