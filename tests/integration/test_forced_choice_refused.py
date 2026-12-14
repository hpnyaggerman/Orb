"""A provider that refuses a forced tool choice gets the call again with auto, and later calls send auto from the start."""

import json
from unittest.mock import patch

import httpx
import pytest

from backend.inference import client as llm_mod
from backend.inference import endpoint_profiles as ep
from backend.inference.client import LLMClient

_REFUSAL = 'tool_choice: type "tool" and "any" are not supported for this model.'
_TOOLS = [{"type": "function", "function": {"name": "pick", "parameters": {"type": "object", "properties": {}}}}]


def _reply():
    call = {"index": 0, "id": "c1", "function": {"name": "pick", "arguments": "{}"}}
    lines = [
        f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [call]}, 'finish_reason': 'tool_calls'}]})}",
        "data: [DONE]",
    ]
    return httpx.Response(200, content="\n".join(lines), headers={"content-type": "text/event-stream"})


async def _call(url, model, choice, sent):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body.get("tool_choice"))
        if body.get("tool_choice") not in ("auto", {"type": "auto"}, None):
            return httpx.Response(400, json={"error": {"message": _REFUSAL}})
        return _reply()

    real = httpx.AsyncClient
    with patch.object(llm_mod.httpx, "AsyncClient", lambda *args, **kwargs: real(transport=httpx.MockTransport(handler))):
        events = [
            e
            async for e in LLMClient(url, "key").complete(
                [{"role": "user", "content": "hi"}], model, tools=_TOOLS, tool_choice=choice
            )
        ]
    return events


@pytest.mark.parametrize("choice", ["required", {"type": "function", "function": {"name": "pick"}}])
async def test_an_openai_route_that_refuses_a_forced_choice_is_answered_with_auto(choice):
    ep._RESOLVED_ROUTES.clear()
    url, model, sent = "https://gateway.test/v1/chat/completions", f"google/claude-{json.dumps(choice)[:6]}", []
    assert ep.honors_forced_tool_choice(url, model)
    events = await _call(url, model, choice, sent)
    assert sent == [choice, "auto"]
    assert any(event["type"] == "done" for event in events)
    # Learned for the session: the next call sends auto at once, and callers stop forcing.
    assert not ep.honors_forced_tool_choice(url, model)
    sent.clear()
    await _call(url, model, choice, sent)
    assert sent == ["auto"]


async def test_an_unrelated_400_is_not_taken_for_a_refused_choice():
    body = {"tool_choice": "required"}
    assert ep.recover_from_error("https://x.test/v1", "m", body, 400, "context length exceeded") is None
    assert body == {"tool_choice": "required"}
