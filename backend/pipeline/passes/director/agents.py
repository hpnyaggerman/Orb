"""Run an agents fragment: its orchestrator sets the tasks, and each task runs as a call of its own."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ....core import build_multimodal_content, fold_key
from ....core.llm_types import CompletionMessage, ParsedToolCall
from ....database.models import GenerationTimingRow
from ....inference import CachedBase, LLMClient, parse_tool_calls
from ....prompting.tool_schemas import (
    DEPLOY_AGENTS_CHOICE,
    DEPLOY_AGENTS_TOOL,
    REPORT_FINDINGS_CHOICE,
    REPORT_FINDINGS_TOOL,
)
from ...timing import timed_events
from .prompts import build_agent_prompt, build_orchestrator_prompt

logger = logging.getLogger(__name__)

# Each agent is one more call before the Writer starts, and each report one more block in front of it.
MAX_AGENTS = 6
MAX_REPORT_CHARS = 4000
_NAME_CHARS = 80


@dataclass(slots=True)
class AgentsResult:
    """What one agents fragment produced this turn: its reports as ``name: findings``, and the calls behind them."""

    reports: list[str] = field(default_factory=list)
    calls: list[ParsedToolCall] = field(default_factory=list)


def deployed(calls: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """The agents a ``deploy_agents`` call sets up, as ``(name, task)`` in its order, at most :data:`MAX_AGENTS`.

    Read permissively: a bare string is a task, a lone object is one agent, an entry without a task is left out, and an agent
    without a name is numbered.
    """
    agents: list[tuple[str, str]] = []
    for call in calls:
        arguments = call.get("arguments")
        if call.get("name") != "deploy_agents" or not isinstance(arguments, Mapping):
            continue
        raw = arguments.get("agents")
        for entry in raw if isinstance(raw, list) else [raw]:
            keyed = (
                {fold_key(str(key)): value for key, value in entry.items()} if isinstance(entry, Mapping) else {"task": entry}
            )
            task, name = keyed.get("task"), keyed.get("name")
            if not isinstance(task, str) or not task.strip():
                continue
            name = " ".join(name.split())[:_NAME_CHARS] if isinstance(name, str) else ""
            agents.append((name or f"Agent {len(agents) + 1}", task.strip()))
    return agents[:MAX_AGENTS]


def findings(calls: Sequence[Mapping[str, Any]]) -> str:
    """The report a ``report_findings`` call carries, cut at :data:`MAX_REPORT_CHARS`; empty when it carries none."""
    for call in calls:
        arguments = call.get("arguments")
        if call.get("name") != "report_findings" or not isinstance(arguments, Mapping):
            continue
        raw = arguments.get("findings")
        if isinstance(raw, list):
            raw = "\n".join(item for item in raw if isinstance(item, str))
        text = raw.strip() if isinstance(raw, str) else ""
        if len(text) > MAX_REPORT_CHARS:
            text = text[: MAX_REPORT_CHARS - 4].rsplit(None, 1)[0] + " ..."
        if text:
            return text
    return ""


def decided_value(reports: Sequence[str]) -> str:
    """The reports as a later Director request lists them among the values decided so far."""
    lines = "".join("\n  - " + report.replace("\n", "\n    ") for report in reports)
    return f"{len(reports)} agent report{'' if len(reports) == 1 else 's'}{lines}"


async def agents_step(
    client: LLMClient,
    base: CachedBase,
    fragment: Mapping[str, Any],
    *,
    user_message: str,
    context: str,
    attachments: Sequence[Mapping[str, Any]],
    decided_fields: Sequence[tuple[str, Any]],
    params: Mapping[str, Any],
    kv_tracker=None,
    timing_entries: list[GenerationTimingRow] | None = None,
) -> AsyncIterator[Mapping[str, Any]]:
    """Yield reasoning deltas and a ``failure`` per failed call, then one done event with an :class:`AgentsResult`.

    The orchestrator's call sets the tasks; each task then runs as one call, one after another, and every report is kept.
    *context* is the turn's fenced context sections, which open every Director request; *params* are the sampler and reasoning
    settings of the lane or profile the fragment runs on.
    """
    result = AgentsResult()
    fid = fragment["id"]
    label = fragment.get("label") or fragment["injection_label"]
    failure = {"type": "failure", "step": "agents", "label": label}

    def forced(tool: dict, choice: dict, request: str, reply: CompletionMessage, row: str) -> AsyncIterator[Mapping[str, Any]]:
        return timed_events(
            base.complete_into(
                client,
                reply,
                label=f"director:{tool['function']['name']}",
                trailing=[{"role": "user", "content": build_multimodal_content(context + request, attachments)}],
                tool_choice=choice,
                kv_tracker=kv_tracker,
                json_schema=tool["function"]["parameters"],
                **params,
            ),
            timing_entries,
            "director",
            row,
            fragment_id=fid,
            stopped=lambda: client.is_aborted,
        )

    plan: CompletionMessage = {}
    request = build_orchestrator_prompt(fragment, user_message, max_agents=MAX_AGENTS, decided_fields=decided_fields)
    try:
        async for event in forced(DEPLOY_AGENTS_TOOL, DEPLOY_AGENTS_CHOICE, request, plan, f"{label}: tasks"):
            yield event
    except Exception as exc:
        # A failed call ends this fragment, not the turn: the rest of the Director and the Writer still run.
        logger.exception("Agents fragment %s: the orchestrator's call failed; nobody is deployed", fid)
        yield {**failure, "error": exc}
        yield {"type": "done", "result": result}
        return
    logger.info("Agents fragment %s orchestrator output:\n%s", fid, json.dumps(plan, default=str))
    calls = parse_tool_calls(plan, fields=["agents"])
    # A stop cut the call short: a task list it left behind is not one to start on.
    if client.is_aborted or not calls:
        yield {"type": "done", "result": result}
        return
    agents = deployed(calls)
    result.calls.append(
        {"name": "deploy_agents", "arguments": {"agents": [{"name": name, "task": task} for name, task in agents]}}
    )

    for name, task in agents:
        if client.is_aborted:
            break
        reply: CompletionMessage = {}
        request = build_agent_prompt(fragment, name, task, user_message, team=len(agents), decided_fields=decided_fields)
        try:
            async for event in forced(REPORT_FINDINGS_TOOL, REPORT_FINDINGS_CHOICE, request, reply, f"{label}: {name}"):
                yield event
        except Exception as exc:
            logger.exception("Agents fragment %s: agent %r failed; its report is left out", fid, name)
            yield {**failure, "error": exc}
            continue
        if client.is_aborted:
            break
        logger.info("Agents fragment %s agent %r output:\n%s", fid, name, json.dumps(reply, default=str))
        if not (report := findings(parse_tool_calls(reply, fields=["findings"]))):
            logger.info("Agents fragment %s: agent %r reported nothing", fid, name)
            continue
        result.reports.append(f"{name}: {report}")
        result.calls.append({"name": "report_findings", "arguments": {"agent": name, "findings": report}})

    yield {"type": "done", "result": result}
