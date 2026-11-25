"""One passage of a saved reply rewritten by the Writer while the rest of the reply stands."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from ..events import CoreTurnEvent
from ..state import TurnState

# How much of the text around the passage a Writer has to repeat, word for word, before it is read as a repeat of that text
# and not as the passage's own opening or close.
_REPEAT_CHARS = 40

_STEER_PASSAGE = "[OOC: Rewrite only this passage of your previous response above:\n\n"
_STEER_DIRECTION = "\n\nFollow this direction: "
_STEER_CLOSE = (
    ". Reply with the rewritten passage alone, with no note before or after it and no quotation marks added around it. It "
    "takes the passage's place while the rest of that response stays word for word, so begin and end where the passage does, "
    "and keep it consistent with the text around it and with the established scene, characters, and continuity.]"
)


def passage_steer(passage: str, direction: str) -> str:
    """The out-of-character turn that asks the Writer for *passage* alone, rewritten as *direction* says.

    Assembled by concatenation rather than string formatting so braces in either text are inert (the message is
    macro-resolved downstream).
    """
    return _STEER_PASSAGE + passage + _STEER_DIRECTION + direction + _STEER_CLOSE


@dataclass(frozen=True, slots=True)
class Frame:
    """The saved reply around a passage: the text that precedes it and the text that follows it, both kept as they are."""

    lead: str
    trail: str

    @classmethod
    def around(cls, content: str, start: int, text: str) -> Frame | None:
        """The frame of *text* at offset *start* of *content*, or None when the reply does not hold that text there."""
        if not text or not content.startswith(text, start):
            return None
        return cls(content[:start], content[start + len(text) :])

    def holding(self, written: str) -> str:
        """The reply with *written* in the passage's place.

        The Writer is asked for the passage alone. One that answers with more repeats the text around it; that is read as
        a repeat when a long stretch of it shows on either side, and is then taken off on both.
        """
        passage = written.strip()
        head, tail = self.lead.strip(), self.trail.strip()
        opens = bool(head) and passage.startswith(head)
        closes = bool(tail) and passage.endswith(tail)
        if (opens and len(head) >= _REPEAT_CHARS) or (closes and len(tail) >= _REPEAT_CHARS):
            if opens:
                passage = passage[len(head) :]
            if closes and passage.endswith(tail):
                passage = passage[: len(passage) - len(tail)]
            passage = passage.strip()
        return self.lead + passage + self.trail


async def write_passage(frame: Frame, state: TurnState, stage: AsyncIterator[CoreTurnEvent]) -> AsyncIterator[CoreTurnEvent]:
    """Run the Writer *stage* for the passage inside *frame*, leaving the whole reply in ``state.resp_text``.

    The stream shows the reply forming around the passage: the text before it ahead of the Writer's first token, the text
    after it once the Writer is done. Whatever ends the stage, what the Writer wrote is put in the passage's place, so a
    stopped or failed rewrite saves a reply and not a fragment of one; a Writer that wrote nothing leaves nothing to save.
    """
    opened = held = False
    try:
        async for event in stage:
            if event["event"] == "token" and not opened:
                opened = True
                if frame.lead:
                    yield {"event": "token", "data": frame.lead}
            yield event
    finally:
        if state.resp_text.strip():
            state.resp_text = frame.holding(state.resp_text)
            held = True
        # The prompt that produced the passage is not one a later Continue of the whole reply can start from.
        state.writer_call = None
    if held and frame.trail:
        yield {"event": "token", "data": frame.trail}
