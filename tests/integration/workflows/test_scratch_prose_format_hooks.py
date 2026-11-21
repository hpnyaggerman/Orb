"""The Prose Format (LLM) workflow on the plug-in framework: how it is registered, where it runs, and what a turn does."""

import backend.database as dbmod
from backend.database import set_workflow_enabled, update_settings
from backend.pipeline import handle_turn
from backend.workflows.prose_format_llm import hooks
from backend.workflows.registry import get_subscription, iter_subscriptions
from backend.workflows.toolkit import HookType

WORKFLOW = "prose_format_llm"
_TOOLS = ("prose_format_analyze", "prose_format_report", "prose_format_patch")


def _call(name, **arguments):
    return {"tool_calls": [{"type": "function", "function": {"name": name, "arguments": arguments}}]}


def _workflow_calls(llm_mock):
    names = [(call["tool_choice"] or {}).get("function", {}).get("name") for call in llm_mock.captured if isinstance(call["tool_choice"], dict)]
    return [name for name in names if name in _TOOLS]


async def _conversation(cid):
    await dbmod.create_conversation(cid, "format", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    await update_settings({"enable_agent": 0, "workflows_globally_enabled": True})
    for other in ("format_consistency", "prose_rewriter", "tts", "image_gen"):
        await set_workflow_enabled(other, False)
    await set_workflow_enabled(WORKFLOW, True)


def test_the_workflow_is_registered_with_three_hooks_and_runs_after_the_other_text_workflows():
    for hook in (HookType.PRE_PIPELINE, HookType.POST_PIPELINE, HookType.ON_DEMAND):
        assert get_subscription(WORKFLOW, hook) is not None, hook
    order = [(sub.workflow_id, sub.priority) for sub in iter_subscriptions(HookType.POST_PIPELINE)]
    ids = [workflow_id for workflow_id, _ in order]
    assert [w for w in ids if w in ("format_consistency", "prose_rewriter", WORKFLOW)] == ["format_consistency", "prose_rewriter", WORKFLOW]
    # Hooks that build audio or images from the reply come after it.
    assert all(priority > -5 for workflow_id, priority in order[ids.index(WORKFLOW) + 1 :]), order


def test_an_inner_event_is_passed_on_only_when_it_has_a_name():
    named = {"event": "reasoning", "data": {"pass": "prose_format_llm:judge", "delta": "thinking"}}
    assert hooks._public(named) == named
    assert hooks._public({"event": "phase_status"}) == {"event": "phase_status", "data": ""}
    for unnamed in ({"type": "result", "values": {}}, {"data": "x"}, {"event": ""}, {"event": None, "type": "loop_done"}):
        assert hooks._public(unnamed) is None


async def test_a_conversation_without_a_recorded_format_costs_no_model_call(client, db, llm_mock):
    cid = "conv-format-dormant"
    await _conversation(cid)
    llm_mock.enqueue_writer('He ran. "Stop!" she said.')
    _ = [event async for event in handle_turn(cid, "hello")]
    assert _workflow_calls(llm_mock) == []
    assert (await dbmod.get_messages(cid))[-1]["content"] == 'He ran. "Stop!" she said.'


async def test_a_recorded_format_is_enforced_by_a_judge_call_and_an_enforce_call(client, db, llm_mock):
    cid = "conv-format-armed"
    await _conversation(cid)
    saved = await client.post_json(
        f"/api/conversations/{cid}/workflows/{WORKFLOW}/trigger", json={"action": "save", "values": {"narration": "between asterisks"}}
    )
    assert saved["armed"] is True
    llm_mock.enqueue_writer('He ran. "Stop!" she said.')
    llm_mock.enqueue_workflow(_call("prose_format_report", violations=[{"excerpt": "He ran.", "category": "narration"}]))
    llm_mock.enqueue_workflow(_call("prose_format_patch", patches=[{"search": "He ran.", "replace": "*He ran.*"}]))
    llm_mock.enqueue_workflow(_call("prose_format_report", violations=[]))
    events = [event async for event in handle_turn(cid, "hello")]

    assert _workflow_calls(llm_mock) == ["prose_format_report", "prose_format_patch", "prose_format_report"]
    assert (await dbmod.get_messages(cid))[-1]["content"] == '*He ran.* "Stop!" she said.'
    labels = [event["data"].get("label") or event["data"].get("state") for event in events if event.get("event") == "phase_status" and event["data"].get("channel") == f"workflow:{WORKFLOW}"]
    assert labels == ["Enforcing format", "done"]


async def test_analyze_now_records_the_format_and_arms_the_conversation(client, db, llm_mock):
    cid = "conv-format-analyze"
    await _conversation(cid)
    trigger = f"/api/conversations/{cid}/workflows/{WORKFLOW}/trigger"
    before = await client.post_json(trigger, json={"action": "get"})
    assert before["armed"] is False and before["schema"]
    element = next(iter(before["schema"]))
    llm_mock.enqueue_workflow(_call("prose_format_analyze", records=[{"category": element, "denotation": "between asterisks"}, {"category": "no such element", "denotation": "x"}]))
    after = await client.post_json(trigger, json={"action": "analyze"})
    assert _workflow_calls(llm_mock) == ["prose_format_analyze"]
    assert after["armed"] is True and after["values"] == {element: "between asterisks"}


async def test_automatic_analysis_runs_once_before_a_turn(client, db, llm_mock):
    cid = "conv-format-auto"
    await _conversation(cid)
    stored = await client.put_json(f"/api/workflows/{WORKFLOW}/config", json={"config": {"max_iterations": 1, "prompt_mode": "minimal", "auto_analyze": True}})
    assert stored["config"]["auto_analyze"] is True
    element = next(iter((await client.post_json(f"/api/conversations/{cid}/workflows/{WORKFLOW}/trigger", json={"action": "get"}))["schema"]))
    llm_mock.enqueue_workflow(_call("prose_format_analyze", records=[{"category": element, "denotation": "plain prose"}]))
    llm_mock.enqueue_writer("He ran.")
    llm_mock.enqueue_workflow(_call("prose_format_report", violations=[]))
    _ = [event async for event in handle_turn(cid, "hello")]
    assert _workflow_calls(llm_mock) == ["prose_format_analyze", "prose_format_report"]
    llm_mock.enqueue_writer("She followed.")
    llm_mock.enqueue_workflow(_call("prose_format_report", violations=[]))
    _ = [event async for event in handle_turn(cid, "again")]
    assert _workflow_calls(llm_mock) == ["prose_format_analyze", "prose_format_report", "prose_format_report"]


async def test_no_violation_means_no_enforce_call_and_an_unchanged_reply(client, db, llm_mock):
    cid = "conv-format-clean"
    await _conversation(cid)
    await client.post_json(f"/api/conversations/{cid}/workflows/{WORKFLOW}/trigger", json={"action": "save", "values": {"narration": "plain"}})
    llm_mock.enqueue_writer("He ran.")
    llm_mock.enqueue_workflow(_call("prose_format_report", violations=[]))
    _ = [event async for event in handle_turn(cid, "hello")]
    assert _workflow_calls(llm_mock) == ["prose_format_report"]
    assert (await dbmod.get_messages(cid))[-1]["content"] == "He ran."
