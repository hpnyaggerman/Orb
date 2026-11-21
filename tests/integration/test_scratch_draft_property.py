"""The draft rule for manual operations over random sequences: the stored rows reproduce the wanted state, are the same when
recomputed, and are none when the draft nets to nothing."""

import random

from backend.core import StateFragment, StateOp, StateView, draft_delta, fold_events, plan_state_ops

_TEXTS = ["The key is missing.", "Mira distrusts the captain.", "The gate closes at dusk.", "A torn map.", "The ward is broken."]
_SWITCHES = ["hide_director", "show_director", "hide_writer", "show_writer", "protect", "unprotect"]


def _shape(view: StateView, fid: str):
    def facts(entry):
        return (entry.entry_id, entry.text, entry.hidden_director, entry.hidden_writer, entry.protected)

    return sorted(facts(e) for e in view.entries.get(fid, {}).values()), sorted(facts(e) for e in view.retired.get(fid, {}).values())


def _random_op(rng: random.Random, view: StateView, fragment: StateFragment) -> StateOp:
    active = list(view.entries.get(fragment.id, {}))
    retired = list(view.retired.get(fragment.id, {}))
    known = active + retired
    kinds = ["add", "revise", "retire", "unretire", *_SWITCHES] if fragment.mode == "entries" else ["set", "clear", "revise", "retire", *_SWITCHES]
    kind = rng.choice(kinds)
    if kind in ("add", "set"):
        return StateOp(kind, fragment.id, text=rng.choice(_TEXTS))
    if kind == "clear":
        return StateOp(kind, fragment.id)
    # Sometimes an entry the operation does not apply to, so that refusals are part of every sequence.
    pool = retired if kind == "unretire" and rng.random() < 0.8 else active if rng.random() < 0.8 else known
    entry = rng.choice(pool) if pool else "missing"
    return StateOp(kind, fragment.id, text=rng.choice(_TEXTS) if kind == "revise" else "", entry_id=entry)


def _apply(rng: random.Random, view: StateView, fragment: StateFragment, count: int, ids) -> None:
    for _ in range(count):
        plan_state_ops([_random_op(rng, view, fragment)], {fragment.id: fragment}, view, source="user", new_id=ids, cap=4)


def test_the_stored_draft_reproduces_the_wanted_state_for_random_sequences():
    rng = random.Random(20261121)
    counter = iter(range(10**9))
    for trial in range(3000):
        mode = "entries" if trial % 3 else "value"
        fragment = StateFragment("threads", "Threads", "Threads", "Open threads.", mode=mode)

        def ids():
            return f"e{next(counter)}"

        base = StateView()
        _apply(rng, base, fragment, rng.randrange(0, 8), ids)
        wanted = base.copy()
        _apply(rng, wanted, fragment, rng.randrange(0, 10), ids)

        rows = draft_delta(base, wanted, fragment)
        replayed = fold_events(rows, base)
        # An entry both created and retired inside the draft leaves nothing: it is not kept as a retired entry.
        active, retired = _shape(wanted, fragment.id)
        expected = (active, [facts for facts in retired if base.knows(fragment.id, facts[0])])
        assert _shape(replayed, fragment.id) == expected, (trial, rows)
        assert draft_delta(base, replayed, fragment) == rows, trial
        if expected == _shape(base, fragment.id):
            assert rows == [], (trial, rows)
        assert all(row["source"] == "user" and row["fragment_id"] == "threads" for row in rows)
        # At most one row per entry and kind.
        assert len({(row["entry_id"], row["op"]) for row in rows}) == len(rows), (trial, rows)
