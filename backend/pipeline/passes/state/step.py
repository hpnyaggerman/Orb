"""Run the ``update_state`` model call and turn its result into validated changes."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from ....core import (
    MAX_ACTIVE_ENTRIES,
    ChatMessage,
    ContentPart,
    Macros,
    StateFragment,
    StateOp,
    StateRejection,
    StateView,
    extract_hyperparams,
    match_folded,
    plan_state_ops,
)
from ....core.llm_types import CompletionMessage
from ....core.settings import Settings
from ....database.models import GenerationTimingRow
from ....inference import CachedBase, LLMClient, parse_tool_calls, reasoning_cfg
from ....prompting.tool_schemas import UPDATE_STATE_CHOICE, build_state_tool
from ...timing import timed_events
from .prompts import AliasedEntry, build_state_request, entry_aliases

if TYPE_CHECKING:
    from ...state import FragmentModel

logger = logging.getLogger(__name__)

_ALIAS = re.compile(r"^\[?\s*(e\d+)\s*\]?$", re.IGNORECASE)


def _blank(value: Any) -> bool:
    """Whether a tool value represents an omitted field."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, list) and all(isinstance(item, str) and not item.strip() for item in value)


def offered_state_ids(base: CachedBase) -> frozenset[str]:
    """Every fragment id the base's shared ``update_state`` schema offers.

    The blob carries every defined state fragment, enabled or not, so a value
    for any of them is one the model was shown rather than an unknown field.
    """
    for schema in base.tools:
        if schema.get("function", {}).get("name") == "update_state":
            return frozenset(schema["function"]["parameters"].get("properties", {})) - {"retire"}
    return frozenset()


@dataclass(slots=True)
class StateStepResult:
    """The ``done`` payload of a state step: applied events and rejected operations."""

    events: list[dict] = field(default_factory=list)
    rejections: list[StateRejection] = field(default_factory=list)


def parse_state_call(
    tool_calls: Sequence[Mapping[str, Any]],
    fragments: Sequence[StateFragment],
    aliases: Sequence[AliasedEntry],
    *,
    known_ids: frozenset[str] = frozenset(),
) -> tuple[list[StateOp], list[StateRejection]]:
    """Map an ``update_state`` call to retirements followed by fragment writes."""
    by_id = {fragment.id: fragment for fragment in fragments}
    by_alias = {alias.alias: alias for alias in aliases}
    retires: list[StateOp] = []
    writes: list[StateOp] = []
    rejections: list[StateRejection] = []
    for call in tool_calls:
        if call.get("name") != "update_state":
            continue
        args = call.get("arguments")
        if not isinstance(args, Mapping):
            rejections.append(StateRejection("", "update", "malformed", "The call's arguments were not an object."))
            continue
        raw_retire = args.get("retire")
        items = [raw_retire] if isinstance(raw_retire, str) else raw_retire
        if isinstance(items, list):
            for item in items:
                if _blank(item):
                    continue
                match = _ALIAS.match(item.strip()) if isinstance(item, str) else None
                alias = by_alias.get(match.group(1).lower()) if match else None
                if alias is None:
                    shown = item if isinstance(item, str) else json.dumps(item)
                    rejections.append(
                        StateRejection("", "retire", "unknown_entry", f"No listed entry {shown!r}.", entry=str(shown))
                    )
                    continue
                retires.append(StateOp("retire", alias.fragment_id, entry_id=alias.entry_id, alias=alias.alias))
        elif raw_retire is not None:
            rejections.append(StateRejection("", "retire", "malformed", "`retire` must be a list of entry ids."))
        for key, value in args.items():
            # Empty values mean keep; models may fill every field in the schema.
            if key == "retire" or _blank(value):
                continue
            fragment = by_id.get(key)
            if fragment is None:
                # The shared schema includes other fragments during split calls.
                if match_folded(key, known_ids) is None:
                    rejections.append(StateRejection(key, "update", "unknown_fragment", f"No state field {key!r}."))
                continue
            if fragment.mode == "entries":
                # A lone string is one new entry, as `retire` accepts one alias.
                if isinstance(value, str):
                    value = [value]
                if not isinstance(value, list):
                    rejections.append(StateRejection(key, "add", "malformed", f"{fragment.label} takes a list of new entries."))
                    continue
                for item in value:
                    if isinstance(item, str):
                        writes.append(StateOp("add", key, text=item))
                    else:
                        rejections.append(StateRejection(key, "add", "malformed", "An entry must be text."))
            elif isinstance(value, str):
                writes.append(StateOp("set", key, text=value))
            else:
                rejections.append(StateRejection(key, "set", "malformed", f"{fragment.label} takes one text value."))
    return [*retires, *writes], rejections


async def state_step(
    client: LLMClient,
    base: CachedBase,
    *,
    settings: Settings,
    fragments: Sequence[StateFragment],
    view: StateView,
    placement: str,
    known_ids: frozenset[str] = frozenset(),
    scene_direction: str = "",
    decision_guidance: str = "",
    user_message: str = "",
    reply_text: str | None = None,
    writer_user_msg: str | list[ContentPart] | None = None,
    kv_tracker=None,
    reasoning_on: bool = False,
    reasoning_prefill: str = "",
    timing_entries: list[GenerationTimingRow] | None = None,
    fragment_models: Mapping[str, FragmentModel] | None = None,
    naming: Macros | None = None,
) -> AsyncIterator[Mapping[str, Any]]:
    """Yield reasoning chunks and a ``failure`` per failed call, then the validated result of the update call(s).

    *naming* fills the names in each fragment's Description for the request and its output constraint; validation keeps the
    fragments as configured.
    """
    result = StateStepResult()
    if not fragments:
        yield {"type": "done", "result": result}
        return

    per_fragment_on = bool(settings.get("director_individual_fragments", 0))
    groups = [[fragment] for fragment in fragments] if per_fragment_on else [list(fragments)]
    hyperparams = extract_hyperparams(settings, lane="agent")
    cap = settings.get("state_entry_cap", MAX_ACTIVE_ENTRIES)
    tag = settings.get("state_turn_tag") or "first"

    for group in groups:
        if client.is_aborted:
            break
        aliases = entry_aliases(group, view)
        shown = [replace(f, description=naming.resolve_prompt(f.description)) for f in group] if naming else group
        # The group's live view of the shared schema: listed in the request and narrowing the call where the transport can.
        live_schema = build_state_tool(shown)
        request = build_state_request(
            shown,
            view,
            aliases,
            placement=placement,
            tool_schema=live_schema,
            reasoning_on=reasoning_on,
            scene_direction=scene_direction,
            decision_guidance=decision_guidance,
            user_message=user_message,
            cap=cap,
            tag=tag,
        )
        if placement == "after_reply":
            # Replay the Writer exchange so each call extends the warm Writer prefix.
            trailing: list[ChatMessage] = [
                {"role": "user", "content": writer_user_msg or ""},
                {"role": "assistant", "content": reply_text or ""},
                {"role": "user", "content": request},
            ]
        else:
            trailing = [{"role": "user", "content": request}]

        # A fragment updated in a call of its own runs it on the profile it names.
        own = fragment_models.get(group[0].id) if fragment_models and per_fragment_on else None
        call_client, call_base, call_params = (
            (own.client, replace(base, model=own.model), own.hyperparams) if own else (client, base, hyperparams)
        )
        resp: CompletionMessage = {}
        try:
            async for event in timed_events(
                call_base.complete_into(
                    call_client,
                    resp,
                    label="update_state",
                    trailing=trailing,
                    tool_choice=UPDATE_STATE_CHOICE,
                    kv_tracker=kv_tracker,
                    json_schema=live_schema["function"]["parameters"],
                    **call_params,
                    **reasoning_cfg(reasoning_on, reasoning_prefill),
                ),
                timing_entries,
                "editor" if placement == "after_reply" else "director",
                group[0].label if per_fragment_on else "State updates (combined)",
                fragment_id=group[0].id if per_fragment_on else "",
                stopped=lambda: client.is_aborted,
            ):
                yield event
        except Exception as exc:
            # Keep the reply saveable if an after-reply update fails.
            logger.exception("State update call failed; keeping this group's state")
            yield {"type": "failure", "error": exc}
            continue
        # A stop cut the call short: its operations may be half-written, so only the groups that finished apply.
        if client.is_aborted:
            break

        raw = json.dumps(resp, default=str)
        logger.info("State step output:\n%s", raw)
        calls = parse_tool_calls(resp, fields=[*(fragment.id for fragment in fragments), "retire"])
        ops, parse_rejections = parse_state_call(calls, group, aliases, known_ids=known_ids)
        events, rejections = plan_state_ops(ops, {fragment.id: fragment for fragment in group}, view, source="agent", cap=cap)
        result.events.extend(events)
        result.rejections.extend([*parse_rejections, *rejections])

    yield {"type": "done", "result": result}
