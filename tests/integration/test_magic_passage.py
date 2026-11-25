"""Magic Rewrite of a selected passage: the Writer writes the passage alone, and every later step works on the whole reply."""

import json

import pytest

from backend.database import get_message_by_id, get_messages, set_workflow_enabled
from backend.pipeline import handle_magic_rewrite
from backend.pipeline.passes.passage import Frame
from tests.integration.test_group_chats import _direct_scene, _latest_child, _three_message_exchange
from tests.integration.workflows._fixtures import make_workflow, register_for_test

LEAD = "The rain had stopped an hour ago, and the yard still smelled of wet stone. "
PASSAGE = "She turned away without a word."
TRAIL = " The door stayed open behind her, and nobody moved to close it."
ORIGINAL = LEAD + PASSAGE + TRAIL
REWRITTEN = "She hesitated, then turned away."
DIRECTION = "make her hesitate first"
SELECTION = {"start": len(LEAD), "text": PASSAGE}


async def _seed_reply(client, llm_mock, reply: str = ORIGINAL) -> tuple[str, int]:
    card = await client.post_json(
        "/api/characters", json={"name": "Aria", "description": "An elf ranger.", "first_mes": "The woods are quiet."}
    )
    cid = await client.create("/api/conversations", json={"character_card_id": card["id"]})
    await client.put_checked("/api/settings", json={"enable_agent": True, "enabled_tools": {"direct_scene": True}})
    # Keep the seeded and rewritten texts exact.
    await set_workflow_enabled("format_consistency", False)
    llm_mock.enqueue_writer(reply)
    _ = (await client.post_checked(f"/api/conversations/{cid}/send", json={"content": "Go on.", "attachments": []})).text
    return cid, [m for m in await get_messages(cid) if m["role"] == "assistant"][-1]["id"]


async def _latest_reply(cid: str) -> dict:
    return [m for m in await get_messages(cid) if m["role"] == "assistant"][-1]


async def test_a_selected_passage_is_rewritten_in_its_place(client, llm_mock):
    cid, original_id = await _seed_reply(client, llm_mock)
    original = await get_message_by_id(original_id)

    llm_mock.enqueue_writer(REWRITTEN)
    start = len(llm_mock.captured)
    events = [event async for event in handle_magic_rewrite(cid, original_id, DIRECTION, passage=(len(LEAD), PASSAGE))]

    sibling = await get_message_by_id((await _latest_reply(cid))["id"])
    assert sibling["id"] != original_id and sibling["content"] == LEAD + REWRITTEN + TRAIL
    assert (sibling["parent_id"], sibling["turn_index"]) == (original["parent_id"], original["turn_index"])
    assert (await get_message_by_id(original_id))["content"] == ORIGINAL, "the reply as it was stays on its own branch"

    # The Writer is asked for the passage alone, by its text and the direction.
    writer = [call for call in llm_mock.captured[start:] if call["pass"] == "writer"][-1]
    asked = json.dumps(writer["messages"][-1], default=str)
    assert PASSAGE in asked and DIRECTION in asked and "passage alone" in asked

    # The reader's stream shows the whole reply forming: what precedes the passage, the passage, what follows it.
    assert "".join(event["data"] for event in events if event["event"] == "token") == LEAD + REWRITTEN + TRAIL
    assert events[-1] == {"event": "done"}


async def test_the_steps_after_the_writer_work_on_the_whole_reply(client, llm_mock):
    cid, original_id = await _seed_reply(client, llm_mock)
    seen: list[str] = []

    async def post_pipeline(ctx):
        seen.append(ctx.draft)
        return
        yield

    with register_for_test(make_workflow("passage_probe", post_pipeline=post_pipeline)):
        llm_mock.enqueue_writer(REWRITTEN)
        answer = await client.post_checked(
            f"/api/conversations/{cid}/messages/{original_id}/magic_rewrite",
            json={"direction": DIRECTION, "selection": SELECTION},
        )
        _ = answer.text

    assert seen == [LEAD + REWRITTEN + TRAIL], "a workflow after the Editor is handed the reply, not the passage"
    sibling = await get_message_by_id((await _latest_reply(cid))["id"])
    assert sibling["content"] == LEAD + REWRITTEN + TRAIL
    assert sibling["writer_draft"] in (None, LEAD + REWRITTEN + TRAIL), "the draft kept for later rewrites is the reply too"


async def test_a_selection_the_reply_no_longer_holds_changes_nothing(client, llm_mock):
    cid, original_id = await _seed_reply(client, llm_mock)
    start = len(llm_mock.captured)

    events = [event async for event in handle_magic_rewrite(cid, original_id, DIRECTION, passage=(3, PASSAGE))]

    assert [event["event"] for event in events] == ["error"] and "select" in events[0]["data"].lower()
    assert len(llm_mock.captured) == start, "no model is called"
    assert (await _latest_reply(cid))["id"] == original_id


async def test_a_writer_that_writes_nothing_leaves_no_version_without_the_passage(client, llm_mock):
    cid, original_id = await _seed_reply(client, llm_mock)

    llm_mock.enqueue_writer("   ")
    _ = [event async for event in handle_magic_rewrite(cid, original_id, DIRECTION, passage=(len(LEAD), PASSAGE))]

    assert LEAD + TRAIL not in [m["content"] for m in await get_messages(cid)]
    assert (await get_message_by_id(original_id))["content"] == ORIGINAL


async def test_a_writer_cut_off_midway_leaves_the_reply_with_what_it_wrote(client, llm_mock):
    cid, original_id = await _seed_reply(client, llm_mock)

    llm_mock.enqueue_writer("She hesitated")
    llm_mock.fail("writer", RuntimeError("the connection dropped"), mid_stream=True)
    events = [event async for event in handle_magic_rewrite(cid, original_id, DIRECTION, passage=(len(LEAD), PASSAGE))]

    assert events[-1]["event"] == "error"
    saved = await _latest_reply(cid)
    assert saved["id"] != original_id and saved["content"] == LEAD + "She hesitated" + TRAIL, "a reply, not a fragment of one"


async def test_a_passage_of_the_greeting_makes_another_greeting(client, llm_mock):
    card = await client.post_json(
        "/api/characters", json={"name": "Aria", "description": "An elf ranger.", "first_mes": "The woods are quiet tonight."}
    )
    cid = await client.create("/api/conversations", json={"character_card_id": card["id"]})
    await set_workflow_enabled("format_consistency", False)
    (greeting,) = await get_messages(cid)

    llm_mock.enqueue_writer("loud")
    _ = [event async for event in handle_magic_rewrite(cid, greeting["id"], "the opposite", passage=(14, "quiet"))]

    (rewrite,) = await get_messages(cid)
    assert rewrite["id"] != greeting["id"]
    assert (rewrite["content"], rewrite["parent_id"], rewrite["turn_index"]) == ("The woods are loud tonight.", None, 0)


async def test_a_passage_of_a_group_reply_is_rewritten_for_its_speaker(client, db, llm_mock):
    conv, members, [_, first_id, target_id] = await _three_message_exchange(client)
    target = await get_message_by_id(target_id)
    word = target["content"].split()[-1]
    at = target["content"].rindex(word)

    llm_mock.enqueue_director(_direct_scene(moods=[], speaking_plan=[]))
    llm_mock.enqueue_writer("Kael: softly")
    answer = await client.post_checked(
        f"/api/conversations/{conv['id']}/messages/{target_id}/magic_rewrite",
        json={"direction": "Make it quieter", "selection": {"start": at, "text": word}},
    )
    _ = answer.text

    rewritten = await _latest_child(db, first_id)
    assert rewritten["id"] != target_id and rewritten["speaker_member_id"] == members[1]["id"]
    assert rewritten["content"] == target["content"][:at] + "softly"


@pytest.mark.parametrize(
    ("written", "held"),
    [
        (REWRITTEN, LEAD + REWRITTEN + TRAIL),
        ("\n" + REWRITTEN + "\n\n", LEAD + REWRITTEN + TRAIL),
        # A model that answers with the whole reply: the text around the passage, repeated word for word, is taken off.
        (LEAD + REWRITTEN + TRAIL, LEAD + REWRITTEN + TRAIL),
        (LEAD + REWRITTEN, LEAD + REWRITTEN + TRAIL),
        (REWRITTEN + TRAIL, LEAD + REWRITTEN + TRAIL),
        # Repeated with nothing in between: the model took the passage out.
        (LEAD + TRAIL.strip(), LEAD + TRAIL),
    ],
)
def test_the_passage_is_held_in_its_place(written, held):
    assert Frame(LEAD, TRAIL).holding(written) == held


def test_a_few_characters_shared_with_the_surroundings_are_not_a_repeat():
    # The passage sits inside a pair of asterisks; a rewrite that opens with an asterisk of its own keeps it.
    assert Frame("*", "* Fine.").holding("*sigh* She left.") == "**sigh* She left.* Fine."
    # A short stretch before the passage is taken off only together with a long one after it.
    assert Frame("She ", TRAIL).holding("She " + REWRITTEN + TRAIL) == "She " + REWRITTEN + TRAIL
    assert Frame("She ", " Yes.").holding("She " + REWRITTEN) == "She She " + REWRITTEN + " Yes."


def test_a_frame_is_taken_from_the_reply_as_saved():
    assert Frame.around(ORIGINAL, len(LEAD), PASSAGE) == Frame(LEAD, TRAIL)
    assert Frame.around(ORIGINAL, len(LEAD) - 1, PASSAGE) is None
    assert Frame.around(ORIGINAL, 0, LEAD.strip()) == Frame("", " " + PASSAGE + TRAIL)
