"""The assistant's writes to a chat's scene state: entries of any state fragment added, edited and retired.

They go through the State tab's own writer under the chat's lane, so a change is recorded as one the user made by hand and is
merged into the latest message's draft like one, or, where a turn is named, recorded on that turn's message.
Protection binds them: a protected entry is left as it is, and one refusal keeps a whole call from changing anything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Any

from pydantic import Field, StringConstraints, field_validator

from ....core import MAX_STATE_TEXT_CHARS
from ....database import get_conversation
from ....database.models import ConversationRow
from ..contracts import AssistantTool, ToolArguments, ToolFailure, ToolOutput, ToolSet, ViewContext
from .host import AssistantHost, ChatUnavailable, HostRefusal
from .targets import ID_CHARS, chat_field, chat_id, clip, not_blank, quoted

# As many changes as one call carries.
_PER_CALL = 12
_LABEL_CHARS = 200
_PROTECTED = "A protected entry is not changed; the user lifts its protection in the Inspector's State tab."

_EntryText = Annotated[str, StringConstraints(min_length=1, max_length=MAX_STATE_TEXT_CHARS)]
_EntryId = Annotated[str, StringConstraints(min_length=1, max_length=ID_CHARS)]


class _Add(ToolArguments):
    conversation_id: str = chat_field()
    fragment_id: str = Field(min_length=1, max_length=ID_CHARS, description="The state fragment, by its fragment_id.")
    texts: list[_EntryText] = Field(
        min_length=1,
        max_length=_PER_CALL,
        description=f"One fact per entry, each at most {MAX_STATE_TEXT_CHARS} characters. A fragment that holds one value "
        "takes one text, and only while it has no value.",
    )
    turn: int = Field(
        default=-1,
        ge=-1,
        description="For a list: the turn the entries are recorded for, a turn_index read_messages gives for a message on "
        "the kept branch (not its #N). -1 records them for the latest message.",
    )

    _blank = field_validator("texts")(not_blank)


class _Edit(ToolArguments):
    conversation_id: str = chat_field()
    entry_id: str = Field(min_length=1, max_length=ID_CHARS, description="The entry, by its entry_id.")
    text: str = Field(
        default="",
        max_length=MAX_STATE_TEXT_CHARS,
        description=f"Its new text, at most {MAX_STATE_TEXT_CHARS} characters. Empty keeps the text it has.",
    )
    turn: int = Field(
        default=-1,
        ge=-1,
        description="For a list entry: the turn it is recorded for from now on, a turn_index read_messages gives for a "
        "message on the kept branch (not its #N), no later than the entry's next change. -1 leaves its turn.",
    )


class _Retire(ToolArguments):
    conversation_id: str = chat_field()
    entry_ids: list[_EntryId] = Field(
        min_length=1, max_length=_PER_CALL, description="The entries, by their entry_id; they may be of different fragments."
    )


def build_state_tools(view: ViewContext, host: AssistantHost) -> list[AssistantTool]:
    """The writes to a chat's scene state, bound to the view the request was sent from."""

    tools = ToolSet()

    @asynccontextmanager
    async def admitted(cid: str) -> AsyncIterator[tuple[ConversationRow, Sequence[Mapping[str, Any]]]]:
        """Hold chat *cid*'s lane through one change: its row and its state fragments, read once admitted."""
        try:
            async with host.admitted(cid):
                conv = await get_conversation(cid)
                if conv is None:
                    raise ToolFailure(f"No chat has the id {cid}.")
                try:
                    panel = await host.chat_state(cid)
                except HostRefusal as exc:
                    raise ToolFailure(str(exc)) from None
                yield conv, panel["fragments"]
        except ChatUnavailable as exc:
            if exc.reason == "deleting":
                raise ToolFailure("That chat is being deleted, so nothing was changed.") from None
            raise ToolFailure(
                "That chat is generating right now, so nothing was changed. Tell the user to ask again once it has finished."
            ) from None

    def located(fragments: Sequence[Mapping[str, Any]], entry_id: str) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        """The fragment and the active entry *entry_id* names."""
        found = [(fragment, entry) for fragment in fragments for entry in fragment["entries"] if entry["entry_id"] == entry_id]
        if not found:
            raise ToolFailure(
                f"No active entry {entry_id} in this chat's state; read_chat_state lists them. Nothing was changed."
            )
        fragment, entry = found[0]
        if not fragment["configured"]:
            raise ToolFailure(
                f"Entry {entry_id} belongs to a fragment that was removed; its saved state is read-only. Nothing was changed."
            )
        return fragment, entry

    async def changed(
        conv: ConversationRow, changes: Sequence[Mapping[str, str]], turn: int | None = None
    ) -> Sequence[Mapping[str, Any]]:
        try:
            return await host.change_chat_state(conv["id"], changes, turn=turn)
        except HostRefusal as exc:
            raise ToolFailure(f"{exc} Nothing was changed.") from None

    def wrote(data: dict[str, Any], summary: str, cid: str) -> ToolOutput:
        return ToolOutput(data, summary, {"conversation_id": cid}, committed=({"kind": "chat_state", "conversation_id": cid},))

    @tools.add(
        "write",
        _Add,
        "Add entries to one state fragment of a chat, a fact each, as the Inspector's State tab adds one by hand. If one of "
        "them cannot be added, none is.",
    )
    async def add_state_entries(args: _Add) -> ToolOutput:
        cid = chat_id(args.conversation_id, view)
        async with admitted(cid) as (conv, fragments):
            fragment = next((f for f in fragments if f["fragment_id"] == args.fragment_id and f["configured"]), None)
            if fragment is None:
                raise ToolFailure(
                    f"This chat has no state fragment {args.fragment_id}; read_chat_state lists them. Nothing was changed."
                )
            label = clip(fragment["label"], _LABEL_CHARS)
            if fragment["mode"] == "value":
                if len(args.texts) > 1:
                    raise ToolFailure(f"{label} holds one value, so it takes one text. Nothing was changed.")
                if fragment["entries"]:
                    raise ToolFailure(f"{label} already holds a value; edit_state_entry changes it. Nothing was changed.")
            op = "set" if fragment["mode"] == "value" else "add"
            turn = None if args.turn < 0 else args.turn
            made = await changed(
                conv, [{"op": op, "fragment_id": fragment["fragment_id"], "text": text} for text in args.texts], turn
            )
        added = [{"entry_id": event["entry_id"], "text": event["text"]} for event in made if event["op"] == "add"]
        data = {"fragment_id": fragment["fragment_id"], "added": added, **({} if turn is None else {"turn": turn})}
        if not added:
            return ToolOutput(
                data, f"{label} of {quoted(conv['title'])} already had that; nothing changed.", {"conversation_id": cid}
            )
        count = "1 entry" if len(added) == 1 else f"{len(added)} entries"
        when = "" if turn is None else f", for turn {turn}"
        return wrote(data, f"Added {count} to {label} of {quoted(conv['title'])}{when}.", cid)

    @tools.add(
        "write",
        _Edit,
        "Replace the text of one entry of a chat's scene state, change the turn a list entry is recorded for, or both; the "
        f"entry keeps its id. {_PROTECTED}",
        idempotent=True,
    )
    async def edit_state_entry(args: _Edit) -> ToolOutput:
        cid = chat_id(args.conversation_id, view)
        text = args.text.strip()
        turn = None if args.turn < 0 else args.turn
        if not text and turn is None:
            raise ToolFailure("Give the entry's new text, the turn it is recorded for, or both.")
        async with admitted(cid) as (conv, fragments):
            fragment, entry = located(fragments, args.entry_id)
            text = text or entry["text"]
            change = {"op": "revise", "fragment_id": fragment["fragment_id"], "entry_id": args.entry_id, "text": text}
            made = await changed(conv, [change], turn)
        label = clip(fragment["label"], _LABEL_CHARS)
        moved = turn is not None and turn != entry["first_turn"]
        edited = {"entry_id": args.entry_id, "fragment_id": fragment["fragment_id"], "text": text}
        data = {"edited": {**edited, "turn": turn} if moved else edited}
        if not made and not moved:
            had = "that text" if turn is None else f"that text and turn {turn}"
            return ToolOutput(data, f"That entry of {label} already had {had}; nothing changed.", {"conversation_id": cid})
        where = f"an entry of {label} of {quoted(conv['title'])}"
        if not made:
            return wrote(data, f"Recorded {where} for turn {turn}.", cid)
        return wrote(data, f"Edited {where}{f' and recorded it for turn {turn}' if moved else ''}.", cid)

    @tools.add(
        "write",
        _Retire,
        "Retire entries of a chat's scene state, of any of its fragments: they leave the state, and the user can bring one "
        f"back in the State tab. If one of them cannot be retired, none is. {_PROTECTED}",
    )
    async def retire_state_entries(args: _Retire) -> ToolOutput:
        cid = chat_id(args.conversation_id, view)
        async with admitted(cid) as (conv, fragments):
            targets = [located(fragments, entry_id) for entry_id in dict.fromkeys(args.entry_ids)]
            changes = [
                {"op": "retire", "fragment_id": fragment["fragment_id"], "entry_id": entry["entry_id"]}
                for fragment, entry in targets
            ]
            await changed(conv, changes)
        retired = [
            {"entry_id": entry["entry_id"], "fragment_id": fragment["fragment_id"], "text": clip(entry["text"], _LABEL_CHARS)}
            for fragment, entry in targets
        ]
        count = "1 entry" if len(retired) == 1 else f"{len(retired)} entries"
        return wrote({"retired": retired}, f"Retired {count} of the state of {quoted(conv['title'])}.", cid)

    return tools
