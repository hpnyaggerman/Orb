"""An agents fragment: its orchestrator sets the tasks, each task runs as a call of its own, and every report joins the guidance."""

import asyncio

import pytest

import backend.database as dbmod
from backend.database import get_interactive_fragment
from backend.database.connection import get_db
from backend.database.queries.character_cards import card_embedded_fragments
from backend.pipeline import handle_turn
from tests.integration.test_assistant import _tools, _use
from tests.integration.test_assistant_fragments import _write

_BRIEF = "Find the plot points the message touches and have each one traced."
_THREADS = {
    "id": "threads",
    "label": "Plot Threads",
    "injection_label": "Plot threads",
    "field_type": "agents",
    "description": _BRIEF,
}
_PACING = {"id": "pacing", "label": "Pacing", "injection_label": "Pacing", "field_type": "string", "description": "The pace."}
_LEDGER = ("The ledger", "Trace the stolen ledger from its theft to now.")
_DEBT = ("The debt", "Trace what Mara owes and to whom.")
_LEDGER_REPORT = "It was stolen in the first chapter and never recovered."
_DEBT_REPORT = "Mara owes the guild forty crowns."
_MESSAGE = "The ledger is gone, and Mara wants her money."
_PLAN = ["aria - Notice the trail", "kael - Explain the ward"]


def _call(name, **args):
    return [{"type": "function", "function": {"name": name, "arguments": args}}]


def _direct(**args):
    return _call("direct_scene", moods=[], **args)


def _deploy(*agents):
    return _call("deploy_agents", agents=[{"name": name, "task": task} for name, task in agents])


def _report(findings):
    return _call("report_findings", findings=findings)


def _text(call):
    content = call["messages"][-1]["content"]
    return content if isinstance(content, str) else "\n".join(part.get("text", "") for part in content)


def _forced(call):
    choice = call["tool_choice"]
    return choice["function"]["name"] if isinstance(choice, dict) else choice


def _agent_calls(llm_mock):
    return [_forced(call) for call in llm_mock.captured if call["pass"] == "director"]


def _one(events, name):
    return [event["data"] for event in events if event.get("event") == name]


async def _chat(client, *, per_fragment, fragments, cid="conv-agents"):
    await dbmod.create_conversation(cid, "agents", "Bot", "a scenario")
    await dbmod.add_message(cid, "assistant", "Greeting.", 0, advance_leaf=True)
    for row in await client.get_json("/api/interactive-fragments"):
        await client.put_checked(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    await client.put_checked(
        "/api/settings",
        json={"enable_agent": True, "enabled_tools": {"direct_scene": True}, "director_individual_fragments": per_fragment},
    )
    for row in fragments:
        await client.post_checked("/api/interactive-fragments", json=row)
    return cid


async def _turn(cid, message=_MESSAGE):
    return [event async for event in handle_turn(cid, message)]


async def test_each_task_runs_on_its_own_and_every_report_joins_the_guidance(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS, _PACING])
    llm_mock.enqueue_director(_deploy(_LEDGER, _DEBT))
    llm_mock.enqueue_director(_report(_LEDGER_REPORT))
    llm_mock.enqueue_director(_report(_DEBT_REPORT))
    llm_mock.enqueue_director(_direct(pacing="slow"))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    assert not _one(events, "error") and not _one(events, "warning"), events

    assert _agent_calls(llm_mock) == ["deploy_agents", "report_findings", "report_findings", "direct_scene", "direct_scene"]
    orchestrator, ledger, debt, pacing, _moods = [call for call in llm_mock.captured if call["pass"] == "director"]

    # The orchestrator is steered by the Description and told how many agents it may deploy.
    assert _BRIEF in _text(orchestrator) and "at most 6" in _text(orchestrator)
    assert _MESSAGE in _text(orchestrator)
    # An agent's prompt is its task: neither the Description nor another agent's task reaches it.
    assert _LEDGER[1] in _text(ledger) and _MESSAGE in _text(ledger)
    assert _DEBT[1] not in _text(ledger) and _BRIEF not in _text(ledger)
    assert _DEBT[1] in _text(debt) and _LEDGER[1] not in _text(debt)

    # A fragment further down is shown the reports as values already decided.
    expected = f"- Plot threads: 2 agent reports\n  - The ledger: {_LEDGER_REPORT}\n  - The debt: {_DEBT_REPORT}"
    assert expected in _text(pacing)

    # The Writer gets them under the Injection label, a line for each agent, in the fragment's place.
    writer = next(call for call in llm_mock.captured if call["pass"] == "writer")
    block = f"Plot threads:\n- The ledger: {_LEDGER_REPORT}\n- The debt: {_DEBT_REPORT}\n\nPacing: slow"
    assert block in _text(writer)

    done = _one(events, "director_done")[0]
    assert done["extra_fields"]["threads"] == [f"The ledger: {_LEDGER_REPORT}", f"The debt: {_DEBT_REPORT}"]
    assert [call["name"] for call in done["tool_calls"]] == [
        "deploy_agents",
        "report_findings",
        "report_findings",
        "direct_scene",
        "direct_scene",
    ]
    assert done["tool_calls"][0]["arguments"] == {
        "agents": [{"name": _LEDGER[0], "task": _LEDGER[1]}, {"name": _DEBT[0], "task": _DEBT[1]}]
    }
    assert done["tool_calls"][1]["arguments"] == {"agent": "The ledger", "findings": _LEDGER_REPORT}
    rows = [row["label"] for row in _one(events, "latency")[-1]["latency_breakdown"] if row["phase"] == "director"]
    assert rows[:3] == ["Plot Threads: tasks", "Plot Threads: The ledger", "Plot Threads: The debt"]
    # The status line names the team while it works and the Director again afterwards.
    assert [step["step"] for step in _one(events, "step_start")][:2] == ["agents", "director"]


async def test_the_teams_calls_carry_what_the_directors_calls_carry(client, llm_mock):
    world = await dbmod.create_world({"name": "World", "is_global": True})
    await dbmod.create_lorebook_entry(
        world["id"], {"name": "Ledger", "content": "The ledger lists every debt.", "keywords": ["ledger"]}
    )
    notes = {"field_type": "state", "state_mode": "entries", "state_update": "manual", "state_inject": "both"}
    brief = {**_THREADS, "description": "Have each thing {{char}} knows about traced."}
    cid = await _chat(
        client,
        per_fragment=1,
        fragments=[{"id": "facts", "label": "Facts", "injection_label": "Facts", "description": "Kept facts.", **notes}, brief],
    )
    await client.post_checked(
        f"/api/conversations/{cid}/state", json={"fragment_id": "facts", "op": "add", "text": "Mara is left-handed."}
    )
    llm_mock.enqueue_reasoning("director", "Two threads at most.")
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report(_LEDGER_REPORT))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    orchestrator, agent, moods = [call for call in llm_mock.captured if call["pass"] == "director"]
    # Lore and saved state open the team's requests as they open the Director's own.
    head = _text(moods).split("[OOC:")[0]
    assert "The ledger lists every debt." in head and "Mara is left-handed." in head
    assert _text(orchestrator).startswith(head) and _text(agent).startswith(head)
    # The Description names whoever is directed, and an agent is not shown it.
    assert "Have each thing Bot knows about traced." in _text(orchestrator)
    assert "knows about traced" not in _text(agent)
    # What the team's calls think joins the Director's reasoning.
    thoughts = "".join(event["delta"] for event in _one(events, "reasoning") if event["pass"] == "director")
    assert "Two threads at most." in thoughts


async def test_without_individual_processing_the_team_reports_before_the_combined_call(client, llm_mock):
    cid = await _chat(client, per_fragment=0, fragments=[_PACING, _THREADS])
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report(_LEDGER_REPORT))
    llm_mock.enqueue_director(_direct(pacing="slow", threads="made up by the combined call"))
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    assert not _one(events, "error") and not _one(events, "warning"), events

    assert _agent_calls(llm_mock) == ["deploy_agents", "report_findings", "direct_scene"]
    combined = [call for call in llm_mock.captured if call["pass"] == "director"][-1]
    assert f"- Plot threads: 1 agent report\n  - The ledger: {_LEDGER_REPORT}" in _text(combined)
    # The combined call is not offered the fragment, and a value it returns for it is not taken.
    assert "threads" not in combined["params"]["json_schema"]["properties"]
    done = _one(events, "director_done")[0]
    assert done["extra_fields"] == {"pacing": "slow", "threads": [f"The ledger: {_LEDGER_REPORT}"]}
    writer = next(call for call in llm_mock.captured if call["pass"] == "writer")
    assert f"Pacing: slow\n\nPlot threads:\n- The ledger: {_LEDGER_REPORT}" in _text(writer)


async def test_an_orchestrator_that_deploys_nobody_adds_nothing(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[{**_THREADS, "cooldown_turns": 2}])
    llm_mock.enqueue_director(_deploy())
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    assert _agent_calls(llm_mock) == ["deploy_agents", "direct_scene"]
    done = _one(events, "director_done")[0]
    assert "threads" not in done["extra_fields"] and "Plot threads" not in done["injection_block"]
    assert done["fragment_cooldowns"] == {}


async def test_at_most_six_agents_run(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS])
    llm_mock.enqueue_director(_deploy(*((f"Point {n}", f"Trace point {n}.") for n in range(1, 9))))
    for n in range(1, 7):
        llm_mock.enqueue_director(_report(f"Found {n}."))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    assert _agent_calls(llm_mock) == ["deploy_agents", *["report_findings"] * 6, "direct_scene"]
    done = _one(events, "director_done")[0]
    assert done["extra_fields"]["threads"] == [f"Point {n}: Found {n}." for n in range(1, 7)]
    assert [agent["name"] for agent in done["tool_calls"][0]["arguments"]["agents"]] == [f"Point {n}" for n in range(1, 7)]


@pytest.mark.parametrize(
    "agents, expected",
    [
        # Bare strings are tasks; a missing or blank name is numbered.
        (
            ["Trace the ledger.", {"task": "Trace the debt."}, {"name": "  ", "task": "Trace the ring."}],
            [("Agent 1", "Trace the ledger."), ("Agent 2", "Trace the debt."), ("Agent 3", "Trace the ring.")],
        ),
        # One agent given as an object rather than a list; entries without a task are left out.
        ({"name": "Solo", "task": "Trace it all."}, [("Solo", "Trace it all.")]),
        ([{"name": "Idle"}, {"name": "Busy", "task": "Trace it."}, 7, None], [("Busy", "Trace it.")]),
        # Keys in another spelling are read as the keys they mean.
        ([{"Name": "Caps", "TASK": "Trace it."}], [("Caps", "Trace it.")]),
    ],
)
async def test_tasks_are_read_permissively(client, llm_mock, agents, expected):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS])
    llm_mock.enqueue_director(_call("deploy_agents", agents=agents))
    for name, _task in expected:
        llm_mock.enqueue_director(_report(f"{name} done."))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    reports = [call for call in llm_mock.captured if call["pass"] == "director" and _forced(call) == "report_findings"]
    assert len(reports) == len(expected)
    for call, (_name, task) in zip(reports, expected, strict=True):
        assert task in _text(call)
    assert _one(events, "director_done")[0]["extra_fields"]["threads"] == [f"{name}: {name} done." for name, _task in expected]


@pytest.mark.parametrize(
    "findings, kept", [(["First.", "Second."], "First.\nSecond."), ("  Padded.  ", "Padded."), ("", None), (None, None)]
)
async def test_findings_are_read_permissively(client, llm_mock, findings, kept):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS])
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_call("report_findings", findings=findings))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    extra = _one(await _turn(cid), "director_done")[0]["extra_fields"]
    assert extra.get("threads") == ([f"The ledger: {kept}"] if kept else None)


async def test_an_overlong_report_is_cut(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS])
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report("word " * 2000))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    report = _one(await _turn(cid), "director_done")[0]["extra_fields"]["threads"][0]
    assert report.startswith("The ledger: word word") and report.endswith("word ...")
    assert len(report) <= len("The ledger: ") + 4000


async def test_a_failed_agent_leaves_the_other_reports(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS])
    llm_mock.enqueue_director(_deploy(_LEDGER, _DEBT))
    llm_mock.fail("director", RuntimeError("connection dropped"), after=1)
    llm_mock.enqueue_director(_report(_DEBT_REPORT))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    assert not _one(events, "error")
    assert [warning["headline"] for warning in _one(events, "warning")] == ['The agents for "Plot Threads" didn\'t finish.']
    done = _one(events, "director_done")[0]
    assert done["extra_fields"]["threads"] == [f"The debt: {_DEBT_REPORT}"]
    rows = [row for row in _one(events, "latency")[-1]["latency_breakdown"] if row["phase"] == "director"]
    assert [(row["label"], row["status"]) for row in rows[:3]] == [
        ("Plot Threads: tasks", "completed"),
        ("Plot Threads: The ledger", "failed"),
        ("Plot Threads: The debt", "completed"),
    ]
    assert any(event.get("event") == "done" for event in events)


async def test_a_failed_orchestrator_leaves_the_turn_running(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS, _PACING])
    llm_mock.fail("director", RuntimeError("connection dropped"))
    llm_mock.enqueue_director(_direct(pacing="slow"))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("She counts the coins.")
    events = await _turn(cid)
    assert not _one(events, "error")
    assert [warning["headline"] for warning in _one(events, "warning")] == ['The agents for "Plot Threads" didn\'t finish.']
    assert _agent_calls(llm_mock) == ["deploy_agents", "direct_scene", "direct_scene"]
    assert _one(events, "director_done")[0]["extra_fields"] == {"pacing": "slow"}


async def test_the_tools_ride_the_shared_list_only_with_an_enabled_agents_fragment(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS, _PACING])
    llm_mock.enqueue_director(_deploy())
    llm_mock.enqueue_writer("One.")
    await _turn(cid)
    blobs = [[tool["function"]["name"] for tool in call["tools"]] for call in llm_mock.captured]
    assert all(names[-2:] == ["deploy_agents", "report_findings"] for names in blobs), blobs
    direct_scene = next(tool for tool in llm_mock.captured[0]["tools"] if tool["function"]["name"] == "direct_scene")
    assert list(direct_scene["function"]["parameters"]["properties"]) == ["pacing", "moods"]


@pytest.mark.kv_divergence_expected
async def test_the_tools_leave_the_shared_list_with_the_fragment_switched_off(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[{**_THREADS, "enabled": False}, _PACING])
    llm_mock.enqueue_writer("One.")
    await _turn(cid)
    assert _agent_calls(llm_mock) == ["direct_scene", "direct_scene"]
    for call in llm_mock.captured:
        assert not {"deploy_agents", "report_findings"} & {tool["function"]["name"] for tool in call["tools"]}


async def _profile(client, url, model):
    endpoint = await client.post_json("/api/endpoints", json={"url": url, "api_key": ""})
    config = await client.post_json(
        f"/api/endpoints/{endpoint['id']}/models", json={"role": "agent", "model_name": model, "temperature": 0.1}
    )
    await client.put_checked(f"/api/endpoints/{endpoint['id']}", json={"agent_active_model_config_id": config["id"]})
    return endpoint["id"]


@pytest.mark.parametrize("per_fragment", [1, 0])
async def test_the_fragments_profile_runs_the_orchestrator_and_its_agents(client, llm_mock, per_fragment):
    cid = await _chat(client, per_fragment=per_fragment, fragments=[], cid=f"conv-agents-{per_fragment}")
    profile = await _profile(client, "http://team.local/v1", "team-model")
    made = await client.post_json("/api/interactive-fragments", json={**_THREADS, "profile_endpoint_id": profile})
    assert made["field_type"] == "agents" and made["profile_endpoint_id"] == profile
    await client.post_checked("/api/interactive-fragments", json=_PACING)
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report(_LEDGER_REPORT))
    llm_mock.enqueue_writer("She counts the coins.")
    await _turn(cid)
    seen = [(_forced(call), call["endpoint"], call["model"]) for call in llm_mock.captured if call["pass"] == "director"]
    assert seen[:2] == [
        ("deploy_agents", "http://team.local/v1", "team-model"),
        ("report_findings", "http://team.local/v1", "team-model"),
    ]
    assert all(endpoint != "http://team.local/v1" for name, endpoint, _model in seen if name == "direct_scene")


async def test_a_cooldown_rests_the_whole_team(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[{**_THREADS, "cooldown_turns": 2}])
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report(_LEDGER_REPORT))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("One.")
    first = await _turn(cid)
    assert _one(first, "director_done")[0]["fragment_cooldowns"] == {"threads": 2}
    start = len(llm_mock.captured)
    llm_mock.enqueue_writer("Two.")
    second = await _turn(cid, "And then?")
    assert [_forced(call) for call in llm_mock.captured[start:] if call["pass"] == "director"] == ["direct_scene"]
    assert "threads" not in _one(second, "director_done")[0]["extra_fields"]


async def test_required_asks_for_at_least_one_agent(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[{**_THREADS, "required": True}])
    llm_mock.enqueue_director(_deploy())
    llm_mock.enqueue_writer("One.")
    await _turn(cid)
    orchestrator = _text(llm_mock.captured[0])
    assert "Deploy at least one agent." in orchestrator and "when nothing calls for one" not in orchestrator


async def test_a_stop_ends_the_team(client, llm_mock):
    cid = await _chat(client, per_fragment=1, fragments=[_THREADS, _PACING])
    llm_mock.enqueue_director(_deploy(_LEDGER, _DEBT))
    orchestrator, first_agent = llm_mock.gate("director"), llm_mock.gate("director")
    orchestrator.release.set()
    turn = asyncio.create_task(_turn(cid))
    await asyncio.wait_for(first_agent.reached.wait(), 5)
    llm_mock.abort()
    first_agent.release.set()
    await asyncio.wait_for(turn, 5)
    assert _agent_calls(llm_mock) == ["deploy_agents", "report_findings"]
    assert not [call for call in llm_mock.captured if call["pass"] == "writer"]


def test_a_card_can_carry_an_agents_fragment():
    card = {"extensions": {"orb": {"fragments": {"interactive": [{**_THREADS, "enabled": True}]}}}}
    _moods, interactive = card_embedded_fragments(card)
    assert [(row["id"], row["field_type"], row["description"]) for row in interactive] == [("threads", "agents", _BRIEF)]


async def test_a_profile_stays_with_the_type_and_leaves_with_it(client):
    profile = await _profile(client, "http://team.local/v1", "team-model")
    await client.post_checked("/api/interactive-fragments", json={**_THREADS, "profile_endpoint_id": profile})
    async with get_db() as conn:
        row = await (
            await conn.execute("SELECT field_type, profile_endpoint_id FROM interactive_fragments WHERE id = 'threads'")
        ).fetchone()
    assert tuple(row) == ("agents", profile)
    changed = await client.put_json("/api/interactive-fragments/threads", json={"field_type": "feedback"})
    assert changed["profile_endpoint_id"] is None


async def _group(client, *, individual_speakers):
    for row in await client.get_json("/api/interactive-fragments"):
        await client.put_checked(f"/api/interactive-fragments/{row['id']}", json={"enabled": False})
    cards = [
        await client.create("/api/characters", json={"name": name, "description": f"{name} private"})
        for name in ("Aria", "Kael")
    ]
    members = [{"character_card_id": card} for card in cards]
    conv = await client.post_json("/api/conversations", json={"kind": "group", "title": "Campfire", "members": members})
    await dbmod.update_settings(
        {"director_individual_speakers": individual_speakers, "enable_agent": 1, "enabled_tools": {"direct_scene": True}}
    )
    await client.post_checked("/api/interactive-fragments", json=_THREADS)
    return conv["id"]


async def _send(client, cid):
    response = await client.post_checked(f"/api/conversations/{cid}/send", json={"content": _MESSAGE})
    assert "event: done" in response.text


async def test_a_group_exchange_runs_the_team_once_and_every_speaker_writes_with_its_reports(client, llm_mock):
    cid = await _group(client, individual_speakers=0)
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report(_LEDGER_REPORT))
    llm_mock.enqueue_director(_call("direct_scene", moods=[], speaking_plan=_PLAN))
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, cid)
    assert _agent_calls(llm_mock) == ["deploy_agents", "report_findings", "direct_scene"]
    writers = [_text(call) for call in llm_mock.captured if call["pass"] == "writer"]
    assert len(writers) == 2 and all(f"Plot threads:\n- The ledger: {_LEDGER_REPORT}" in text for text in writers)


async def test_speakers_directed_one_by_one_each_get_a_team_of_their_own(client, llm_mock):
    cid = await _group(client, individual_speakers=1)
    llm_mock.enqueue_director(_call("direct_scene", speaking_plan=_PLAN))
    llm_mock.enqueue_director(_deploy(_LEDGER))
    llm_mock.enqueue_director(_report("Aria saw the theft."))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("I found tracks.")
    llm_mock.enqueue_director(_deploy(_DEBT))
    llm_mock.enqueue_director(_report("Kael holds the note."))
    llm_mock.enqueue_director(_direct())
    llm_mock.enqueue_writer("The ward is broken.")
    await _send(client, cid)
    # The exchange's opening only casts the speakers; each speaker's own Director run deploys a team.
    team = ["deploy_agents", "report_findings", "direct_scene"]
    assert _agent_calls(llm_mock) == ["direct_scene", *team, *team]
    aria, kael = [_text(call) for call in llm_mock.captured if call["pass"] == "writer"]
    assert "Aria saw the theft." in aria and "Kael holds the note." not in aria
    assert "Kael holds the note." in kael and "Aria saw the theft." not in kael


async def test_the_assistant_creates_and_lists_an_agents_fragment(client):
    tools = await _tools(mode="library")
    made = await _write(
        tools, "create_interactive_fragment", label="Plot Threads", field_type="agents", description=_BRIEF, required=True
    )
    assert made.ids["fragment_id"] == "plot_threads"
    stored = await get_interactive_fragment("plot_threads")
    assert stored is not None and (stored["field_type"], stored["required"]) == ("agents", 1)
    listed, _ = await _use(tools, "list_fragments", kind="interactive", query="plot")
    row = next(row for row in listed["rows"] if row["id"] == "plot_threads")
    assert (row["field_type"], row["stage"]) == ("agents", "director")
