"""The id rule beyond the two create routes: a stored colliding pair, the assistant's generated ids, and card fragments."""

import logging

import backend.database as dbmod
from backend.core import match_folded
from backend.database.queries.character_cards import card_embedded_fragments, merge_fragments_by_id
from backend.features.assistant.tools.fragments import new_fragment_id
from backend.pipeline import handle_turn
from backend.pipeline.context import load_pipeline_context

F = {"label": "Twist", "description": "What happens next.", "field_type": "string", "injection_label": "Twist"}
M = {"label": "Slow", "description": "A patient scene.", "prompt_text": "Write slowly."}


async def test_a_stored_colliding_pair_logs_a_warning_and_the_turn_completes(client, db, llm_mock, caplog):
    cid = "conv-collide"
    await dbmod.create_conversation(cid, "collide", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    for row in (await client.get("/api/fragments")).json():
        await client.put(f"/api/fragments/{row['id']}", json={"enabled": False})
    await client.put("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    # The create queries check nothing, as a preset merge does not: both rows of each pair are stored.
    for fid in ("plot-twist", "Plot_Twist"):
        assert await dbmod.create_interactive_fragment({**F, "id": fid}) is not None
    for fid in ("slow-burn", "SlowBurn"):
        await dbmod.create_mood_fragment({**M, "id": fid})
    llm_mock.enqueue_director(
        [{"type": "function", "function": {"name": "direct_scene", "arguments": {"moods": ["slow_burn"], "plot_twist": "A stranger arrives."}}}]
    )
    llm_mock.enqueue_writer("She walks on.")
    with caplog.at_level(logging.WARNING, logger="backend.pipeline.context"):
        events = [event async for event in handle_turn(cid, "hello")]

    warnings = [record.getMessage() for record in caplog.records if record.name == "backend.pipeline.context"]
    assert any("Interactive fragments 'plot-twist' and 'Plot_Twist'" in text for text in warnings), warnings
    assert any("Mood fragments 'slow-burn' and 'SlowBurn'" in text for text in warnings), warnings
    done = next(event["data"] for event in events if event.get("event") == "director_done")
    # The shared wire spelling is read as the first of each pair, and the turn runs to its reply.
    assert done["extra_fields"] == {"plot-twist": "A stranger arrives."}
    assert done["active_moods"] == ["slow-burn"]
    assert (await dbmod.get_messages(cid))[-1]["content"] == "She walks on."


def test_the_assistants_generated_id_avoids_a_folded_match():
    made = new_fragment_id("Next Event", ["next-event", "moods", "speaking_plan", "retire"])
    assert made == "next_event_2"
    assert match_folded(made, ["next-event"]) is None
    assert new_fragment_id("Speaking Plan", ["moods", "speaking_plan", "retire"]) == "speaking_plan_2"


def _card(interactive):
    return {"extensions": {"orb": {"fragments": {"interactive": interactive}}}}


def test_a_card_fragment_under_a_reserved_name_or_folding_like_another_is_dropped():
    entry = {"label": "X", "description": "d", "injection_label": "X"}
    _, interactive = card_embedded_fragments(
        _card([{**entry, "id": "speaking-plan"}, {**entry, "id": "retire"}, {**entry, "id": "next-event"}, {**entry, "id": "next_event"}])
    )
    assert [row["id"] for row in interactive] == ["next-event"]


def test_two_cards_contribute_ids_that_fold_alike_once_and_globals_win():
    merged = merge_fragments_by_id([{"id": "next-event", "label": "Global"}], [{"id": "next_event", "label": "Card A"}, {"id": "mood2"}])
    assert [row["id"] for row in merged] == ["next-event", "mood2"]
    merged = merge_fragments_by_id([], [{"id": "next_event", "label": "Card A"}, {"id": "nextevent", "label": "Card B"}])
    assert [row["label"] for row in merged] == ["Card A"]


async def test_a_card_fragment_yields_to_a_global_variant_and_stands_in_while_it_is_disabled(client, db):
    for row in (await client.get("/api/interactive-fragments")).json():
        await client.put(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    made = await client.post("/api/interactive-fragments", json={**F, "id": "card-trust", "label": "Global"})
    assert made.status_code == 200, made.text
    ext = {"orb": {"fragments": {"interactive": [{"id": "card_trust", "label": "From the card", "description": "d", "injection_label": "T"}]}}}
    card = await client.post_json("/api/characters", json={"name": "FragChar", "extensions": ext})
    cid = (await client.post_json("/api/conversations", json={"character_card_id": card["id"]}))["id"]

    ctx = await load_pipeline_context(cid)
    assert [(row["id"], row["label"]) for row in ctx.interactive_fragments] == [("card-trust", "Global")]

    await client.put("/api/interactive-fragments/card-trust", json={"enabled": False})
    ctx = await load_pipeline_context(cid)
    assert [(row["id"], row["label"]) for row in ctx.interactive_fragments] == [("card_trust", "From the card")]
