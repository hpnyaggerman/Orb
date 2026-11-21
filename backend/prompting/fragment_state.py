"""Render state fragments' current state for the passes that receive it."""

from __future__ import annotations

from collections.abc import Sequence

from ..core import StateFragment, StateView, turn_tag

STATE_BLOCK_HEADING = "**Current State**"


def render_state_block(
    fragments: Sequence[StateFragment],
    view: StateView,
    *,
    reader: str,
    prior: StateView | None = None,
    tag: str | None = None,
    replay: bool = False,
) -> str:
    """Render the state *reader* ("director" or "writer") is sent, showing before-Writer changes as ``old -> new``.

    The entries of a list fragment carry the turn tag *tag* selects ("first" or "edit"); none when it is unset. *replay* renders
    the Writer's block as Agent calls made after the reply are sent it again: without what is hidden from the Director.
    """
    parts: list[str] = []
    for fragment in fragments:
        entries = [
            entry
            for entry in view.active(fragment.id)
            if not entry.hidden_from(reader) and not (replay and entry.hidden_director)
        ]
        if not entries:
            continue
        if fragment.mode == "value" and len(entries) == 1:
            value = entries[0].text
            old = prior.active(fragment.id) if prior is not None else []
            if len(old) == 1 and old[0].text and old[0].text != value:
                value = f"{old[0].text} -> {value}"
            parts.append(f"{fragment.heading}: {value}")
        else:
            which = tag if fragment.mode == "entries" else None
            parts.append(fragment.heading + ":\n" + "\n".join(f"- {entry.text}{turn_tag(entry, which)}" for entry in entries))
    if not parts:
        return ""
    return "\n\n".join([STATE_BLOCK_HEADING, *parts])
