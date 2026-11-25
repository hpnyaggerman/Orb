# Agents Fragments

An agents fragment hands part of a turn's preparation to a small team of model calls. Before the reply is written, the fragment's **orchestrator** reads the conversation and your next message and decides which tasks are worth doing. Each task then runs as an **agent**: a call of its own that reads the same conversation, works only on that task, and reports back. Every report is added to the Writer's Scene Guidance under the fragment's Injection label, a line for each agent.

Use one when a single Director value is too little: tracing each plot point a message touches, checking what each character present knows, weighing several ways a scene could go.

## Set one up

1. Create or edit an [interactive fragment](director.md#interactive-fragments).
2. Set **Field Type** to **agents (deploys a team)**.
3. Write the **Description** as the orchestrator's brief: what to look for, and what each agent should work out. For example: `Find the plot points the user's message touches. For each one, deploy an agent to trace how it has developed so far and which beats are still open.`
4. Set the **Injection Label**, the heading the reports are sent to the Writer under.

The Agent and the **Direction** tool must be on, as for the Director's other fragments.

## What each call sees

The orchestrator gets your Description and sets the tasks itself: for each agent a short name and the instructions that agent works from.

An agent gets its task and nothing of the Description, so the task is the agent's whole prompt. Like every Director call, each of these calls also has the conversation, the lore, the saved state and the decisions sent to the Director, the values decided earlier this turn, and your next message.

The reports reach the Writer as written:

```text
Plot threads:
- The ledger: Stolen in the first chapter and never recovered. Open: who hired the thief.
- The debt: Mara owes the guild forty crowns, due at the new moon.
```

## Order

With **Individual fragment processing** on, the fragment runs at its place among the Director's fragments: it is shown the values decided above it, and the fragments below it and the mood choice are shown its reports. With it off, agents fragments run first and the combined Director call is shown their reports.

In a group chat the fragment runs wherever the Director directs: once per exchange, with every speaker writing from the same reports, or once per speaker when speakers are directed one by one.

## Settings that apply

- **Required**: the orchestrator must deploy at least one agent. Without it the orchestrator may deploy none, and nothing is added that turn.
- **Cooldown**: after a turn with reports, the whole fragment rests for that many turns: no orchestrator and no agents.
- **Profile**: the orchestrator and its agents run on the profile the fragment names, with or without Individual fragment processing.

## Limits and cost

| Limit | Value |
|---|---|
| Agents per fragment and turn | 6 |
| Characters per report | 4,000 |

Each agents fragment adds one call for the orchestrator and one per agent before the Writer starts. The calls run one after another on the Agent's model, each reusing the cached conversation. An agent makes one pass and has no tools of its own; the orchestrator does not read the reports and makes no second round.

A call that fails ends only itself: the other agents still report, a warning names the fragment, and the reply is written. Stopping the turn stops the team.

## In the Inspector

**Tool Calls** lists the orchestrator's `deploy_agents` call with the tasks it set, and one `report_findings` entry per report. **Agent Latency** has a row for the orchestrator and one per agent. The reports themselves are in the **Injection Block**.

## Character cards

A card can carry an agents fragment like any other [card fragment](card-fragments.md), with `"field_type": "agents"`.
