import { api } from "./api.js";
import { confirmDelete } from "./modal.js";
import { interactiveFragmentsView, S, subscribe } from "./state.js";
import { requestSendPermission } from "./tabLock.js";
import { $, convUrl, esc, escAttr, toast } from "./utils.js";

const SOURCE_LABELS = { agent: "Agent", user: "You", carried: "Carried" };
const UPDATE_LABELS = { after_reply: "After reply", before_writer: "Before Writer", manual: "Manual" };
const INJECT_LABELS = { off: "Not injected", director: "To Director", writer: "To Writer", both: "To both" };
const HISTORY_VERBS = {
  add: "added",
  revise: "revised",
  retire: "retired",
  unretire: "unretired",
  hide_director: "hid from the Director",
  show_director: "showed to the Director",
  hide_writer: "hid from the Writer",
  show_writer: "showed to the Writer",
  protect: "protected",
  unprotect: "unprotected",
};
// The operations that name one entry and carry no text, sent as they are clicked.
const ENTRY_ACTIONS = new Set([
  "retire",
  "unretire",
  "hide_director",
  "show_director",
  "hide_writer",
  "show_writer",
  "protect",
  "unprotect",
]);

// The last GET /state reply, for the conversation it was read for.
let panel = null;
let panelConvId = null;
let loadSeq = 0;
// The one open inline editor: { fragmentId, op: "set" | "add" | "revise", entryId, text, turn }. ``text`` is the live draft,
// so a re-render (a finished turn, a history load) keeps what the user typed. ``turn`` is the turn a list entry is
// recorded for: null for an added one that goes onto the latest message, and the turn an edited one has until another is
// picked.
let editing = null;
// Set when an editor opens, so only that render takes focus.
let focusEditor = false;
// A manual write in flight; further clicks wait for it.
let writing = false;
// Fragments whose history is expanded, and their loaded history. ``historyGen`` retires history reads that started
// before the state last changed; the cached history stays on screen until its re-read replaces it.
const historyOpen = new Set();
const historyCache = new Map();
let historyGen = 0;

/** Whether the Inspector is open on its State tab. */
function isShown() {
  return S.inspectorTab === "state" && Boolean($("inspector")?.classList.contains("open"));
}

// Switched on or not: the switch only stops the Agent from writing a fragment, and its state is still kept by hand.
function hasStateFragment() {
  return interactiveFragmentsView().some((f) => f.field_type === "state");
}

/** Offer the Inspector's State tab while there is state to show or a fragment to fill it. */
export function updateStateTab() {
  const hasState = panelConvId === S.activeConvId && Boolean(panel?.has_state);
  const on = Boolean(S.activeConvId) && (hasStateFragment() || hasState);
  $("inspector-tab-row")?.classList.toggle("hidden", !on);
  if (!on && S.inspectorTab === "state") {
    document.dispatchEvent(new CustomEvent("inspector-tab-request", { detail: "main" }));
  }
}

function resetForConversation(cid) {
  if (panelConvId === cid) return;
  panel = null;
  panelConvId = cid;
  editing = null;
  historyOpen.clear();
  historyCache.clear();
  historyGen++;
  // Take the previous conversation's state off screen until this one's arrives.
  if (isShown()) renderMessage("Loading…");
}

function dropStaleEditor() {
  if (!editing) return;
  const f = panel?.fragments.find((x) => x.fragment_id === editing.fragmentId);
  const { op, entryId } = editing;
  const offered =
    op === "revise" ? f?.entries.some((e) => e.entry_id === entryId) : f?.mode === (op === "add" ? "entries" : "value");
  if (!offered || f.read_only) editing = null;
  else if (editing.turn != null && !panel.turns.some((t) => t.turn_index === editing.turn)) {
    editing.turn = op === "revise" ? firstTurn(f, entryId) : null;
  }
}

/** Reload state for the active conversation and refresh the State tab if it is showing. */
export async function refreshState() {
  const cid = S.activeConvId;
  const seq = ++loadSeq;
  resetForConversation(cid);
  if (!cid) {
    updateStateTab();
    if (isShown()) render();
    return;
  }
  let data;
  try {
    data = await api.get(convUrl(cid, "state"));
  } catch (e) {
    if (seq !== loadSeq) return;
    if (isShown()) renderMessage(e.message);
    return;
  }
  if (seq !== loadSeq) return;
  panel = data;
  dropStaleEditor();
  historyGen++;
  updateStateTab();
  if (isShown()) {
    render();
    await Promise.all([...historyOpen].map(loadHistory));
  }
}

export async function renderStatePanel() {
  if (panel && panelConvId === S.activeConvId) render();
  else renderMessage("Loading…");
  await refreshState();
}

function renderMessage(text) {
  const el = $("state-panel-content");
  if (el) el.innerHTML = `<div class="state-empty">${esc(text)}</div>`;
}

function render() {
  const el = $("state-panel-content");
  if (!el) return;
  if (!S.activeConvId) {
    renderMessage("No conversation selected.");
    return;
  }
  if (!panel) return;
  if (!panel.fragments.length) {
    el.innerHTML = `<div class="state-empty">No state fragments. Add an interactive fragment of type State.</div>`;
    return;
  }
  // A re-render replaces the editor; keep the caret of someone typing in it.
  const active = document.activeElement;
  const caret =
    active?.classList.contains("state-editor-input") && el.contains(active)
      ? [active.selectionStart, active.selectionEnd]
      : null;
  el.innerHTML = panel.fragments.map(fragmentHtml).join("");
  const input = (focusEditor || caret) && el.querySelector(".state-editor-input");
  focusEditor = false;
  if (input) {
    input.focus();
    const [start, end] = caret || [input.value.length, input.value.length];
    input.setSelectionRange(start, end);
  }
}

function openEditor(fragmentId, op, entryId, text, turn = null) {
  editing = { fragmentId, op, entryId, text, turn };
  focusEditor = true;
  render();
}

function button(action, label, { entryId = "", cls = "", disabled = false, title = "", pressed = null } = {}) {
  const entry = entryId ? ` data-entry-id="${escAttr(entryId)}"` : "";
  const tip = title ? ` title="${escAttr(title)}"` : "";
  const aria = pressed === null ? "" : ` aria-pressed="${pressed}"`;
  return `<button type="button" class="btn btn-xs${cls ? ` ${cls}` : ""}" data-state-action="${action}"${entry}${tip}${aria}${disabled ? " disabled" : ""}>${label}</button>`;
}

function badge(label, tip, cls = "") {
  return ` <span class="inspect-chip pill${cls}" title="${escAttr(tip)}">${label}</span>`;
}

function badgesHtml(f) {
  let html = "";
  if (!f.configured) html += badge("Deleted", "The fragment was deleted; its saved state is read-only.");
  else if (!f.enabled) {
    html += badge(
      "Agent off",
      "Switched off: the Agent does not update it. Its saved state is still sent as Inject says, and you can change it here.",
    );
  }
  if (f.origin === "card") html += badge("Card", "Embedded in the character card.");
  if (f.full) html += badge("Full", "The list holds the most entries it can. Retire one before adding.", " danger");
  return html;
}

function describe(f) {
  if (!f.configured) return "";
  // No limit is set when the cap is off.
  const of = panel.limits.entries == null ? "" : `/${panel.limits.entries}`;
  const mode = f.mode === "entries" ? `List ${f.entries.length}${of}` : "Value";
  return [mode, UPDATE_LABELS[f.update] || f.update, INJECT_LABELS[f.inject] || f.inject].join(" · ");
}

function entryMeta(entry) {
  const parts = [];
  if (entry.turn_index != null) {
    // The turn the entry is recorded for, and the turn its text was last changed when that is another.
    const first = entry.first_turn;
    parts.push(
      first != null && first !== entry.turn_index
        ? `Turn ${first}, edited turn ${entry.turn_index}`
        : `Turn ${entry.turn_index}`,
    );
  }
  parts.push(SOURCE_LABELS[entry.source] || entry.source);
  if (entry.hidden_director) parts.push("Hidden from Director");
  if (entry.hidden_writer) parts.push("Hidden from Writer");
  if (entry.protected) parts.push("Protected");
  return parts.join(" · ");
}

/** Who is sent the entry, and whether the Agent may change it: one switch each. */
function curationButtons(entry) {
  const entryId = entry.entry_id;
  const reader = (key, name, hidden) =>
    button(hidden ? `show_${key}` : `hide_${key}`, name, {
      entryId,
      pressed: !hidden,
      cls: hidden ? "" : "btn-active",
      title: hidden ? `Hidden from the ${name}. Click to show it.` : `Shown to the ${name}. Click to hide it.`,
    });
  return (
    reader("director", "Director", entry.hidden_director) +
    reader("writer", "Writer", entry.hidden_writer) +
    button(entry.protected ? "unprotect" : "protect", entry.protected ? "Unprotect" : "Protect", {
      entryId,
      title: entry.protected ? "The Agent may change this again." : "Keep the Agent from changing this.",
    })
  );
}

function isEditing(f, op, entryId = "") {
  return editing?.fragmentId === f.fragment_id && editing.op === op && (editing.entryId || "") === entryId;
}

/** The turn an entry's record sits on, which is the one it is recorded for. */
function firstTurn(f, entryId) {
  return f.entries.find((e) => e.entry_id === entryId)?.first_turn ?? null;
}

/** The turn a list entry is recorded for: an added one's is the latest message unless another is picked, an edited one's is its own. */
function turnSelectHtml() {
  const turns = panel.turns;
  if (turns.length < 2) return "";
  const last = turns.length - 1;
  const options = turns
    .map((t, i) => {
      // An added entry goes onto whichever message is the latest when it is saved, so that choice names no turn.
      const latest = editing.op === "add" && i === last;
      // #N is the number the chat window gives the message: its place on the branch.
      const where = `${t.turn_index} (#${i + 1})`;
      const label = latest
        ? `Latest: turn ${where}`
        : `Turn ${where} - ${t.role === "user" ? "You" : "Reply"}: ${t.preview}`;
      const chosen = latest ? editing.turn == null : editing.turn === t.turn_index;
      return `<option value="${latest ? "" : t.turn_index}"${chosen ? " selected" : ""}>${esc(label)}</option>`;
    })
    .reverse()
    .join("");
  return `<label class="state-editor-turn" title="The turn the entry is recorded for. A later change of its text shows the turn of that change.">
      <span class="state-entry-meta">For</span>
      <select class="state-editor-turn-select">${options}</select>
    </label>`;
}

function editorHtml() {
  const { text, op, fragmentId } = editing;
  const limit = panel.limits.text;
  const list = panel.fragments.find((f) => f.fragment_id === fragmentId)?.mode === "entries";
  return `<div class="state-editor">
    <textarea class="state-editor-input" rows="3" maxlength="${limit}">${esc(text)}</textarea>
    ${list && (op === "add" || op === "revise") ? turnSelectHtml() : ""}
    <div class="state-editor-foot">
      <span class="state-editor-count">${text.length}/${limit}</span>
      ${button("cancel", "Cancel")}${button("save", "Save", { cls: "btn-accent" })}
    </div>
  </div>`;
}

function entryHtml(f, entry, actions) {
  if (isEditing(f, "revise", entry.entry_id) || (isEditing(f, "set") && actions === "value")) {
    return `<div class="state-entry">${editorHtml()}</div>`;
  }
  let buttons = "";
  if (!f.read_only) {
    buttons =
      curationButtons(entry) +
      (actions === "value"
        ? button("edit-value", "Edit") + button("clear", "Clear", { cls: "btn-danger" })
        : button("revise", "Edit", { entryId: entry.entry_id }) +
          button("retire", "Retire", { entryId: entry.entry_id, cls: "btn-danger" }));
  }
  return `<div class="state-entry${entry.source === "user" ? " user-entry" : ""}">
    <div class="state-entry-text">${esc(entry.text)}</div>
    <div class="state-entry-foot">
      <span class="state-entry-meta">${esc(entryMeta(entry))}</span>
      ${buttons ? `<span class="state-entry-actions">${buttons}</span>` : ""}
    </div>
  </div>`;
}

/** A list's retired entries, each with the control that brings it back. */
function retiredHtml(f) {
  if (!f.retired?.length) return "";
  const tip = f.full ? "The list is full: retire an entry first" : "";
  const rows = f.retired
    .map((entry) => {
      const back = f.read_only
        ? ""
        : `<span class="state-entry-actions">${button("unretire", "Unretire", { entryId: entry.entry_id, disabled: f.full, title: tip })}</span>`;
      return `<div class="state-entry retired">
        <div class="state-entry-text">${esc(entry.text)}</div>
        <div class="state-entry-foot"><span class="state-entry-meta">${esc(entryMeta(entry))}</span>${back}</div>
      </div>`;
    })
    .join("");
  return `<div class="state-note state-retired-head">Retired</div>${rows}`;
}

function bodyHtml(f) {
  const entries = f.entries;
  if (f.mode === "value" && entries.length === 1) return entryHtml(f, entries[0], "value");
  const rows = entries.map((entry) => entryHtml(f, entry, "entries")).join("");
  const parts = [];
  if (f.several_values) {
    parts.push(`<div class="state-note">Several values are active; the next update keeps only one.</div>`);
  }
  const adding = isEditing(f, f.mode === "value" ? "set" : "add");
  if (!entries.length && !adding)
    parts.push(`<div class="state-empty">${f.mode === "value" ? "No value yet." : "No entries yet."}</div>`);
  parts.push(rows);
  if (f.read_only) return parts.join("") + retiredHtml(f);
  if (f.mode === "value") {
    if (isEditing(f, "set")) parts.push(editorHtml());
    else {
      const tip = entries.length > 1 ? "Replace them all with one value" : "";
      parts.push(
        `<div class="state-frag-actions">${button("set", "Set value", { title: tip })}${entries.length > 1 ? button("clear", "Clear", { cls: "btn-danger" }) : ""}</div>`,
      );
    }
  } else if (isEditing(f, "add")) {
    parts.push(editorHtml());
  } else {
    const tip = f.full ? "The list is full: retire an entry first" : "";
    const all = entries.length
      ? button("hide_all", "Hide all", { title: "Hide every entry from the Director and the Writer" }) +
        button("show_all", "Show all", { title: "Show every entry to the Director and the Writer" })
      : "";
    parts.push(
      `<div class="state-frag-actions">${all}${button("add", "Add entry", { disabled: f.full, title: tip })}</div>`,
    );
  }
  return parts.join("") + retiredHtml(f);
}

function historyHtml(f) {
  if (!historyOpen.has(f.fragment_id)) return "";
  const events = historyCache.get(f.fragment_id);
  if (!events) return `<div class="state-history"><div class="state-empty">Loading…</div></div>`;
  if (!events.length)
    return `<div class="state-history"><div class="state-empty">No changes on this branch.</div></div>`;
  const rows = events
    .map((e) => {
      const who = SOURCE_LABELS[e.source] || e.source;
      const turn = e.turn_index != null ? `Turn ${e.turn_index} · ` : "";
      const text = e.text ? `<div class="state-history-text">${esc(e.text)}</div>` : "";
      return `<li class="state-history-row"><span class="state-history-meta">${esc(`${turn}${who} ${HISTORY_VERBS[e.op] || e.op}`)}</span>${text}</li>`;
    })
    .join("");
  return `<ol class="state-history">${rows}</ol>`;
}

function fragmentHtml(f) {
  const cls = `state-frag${f.read_only ? " read-only" : ""}${f.full ? " full" : ""}`;
  const open = historyOpen.has(f.fragment_id);
  const desc = describe(f);
  const deletion = f.configured
    ? ""
    : `<div class="state-frag-actions">${button("delete-orphan", "Delete saved state", { cls: "btn-danger" })}</div>`;
  return `<section class="${cls}" data-fragment-id="${escAttr(f.fragment_id)}">
    <div class="state-frag-head">
      <span class="state-frag-label">${esc(f.label || f.fragment_id)}${badgesHtml(f)}</span>
      ${button("history", "History", { cls: open ? "btn-active" : "", pressed: open })}
    </div>
    ${desc ? `<div class="state-frag-desc">${esc(desc)}</div>` : ""}
    ${bodyHtml(f)}
    ${deletion}
    ${historyHtml(f)}
  </section>`;
}

async function loadHistory(fragmentId) {
  const cid = S.activeConvId;
  const gen = historyGen;
  try {
    const events = await api.get(`${convUrl(cid, "state", "history")}?fragment_id=${encodeURIComponent(fragmentId)}`);
    if (cid !== S.activeConvId || gen !== historyGen || !historyOpen.has(fragmentId)) return;
    historyCache.set(fragmentId, events);
  } catch (e) {
    toast(e.message, true);
    historyOpen.delete(fragmentId);
  }
  if (isShown()) render();
}

async function applyOperation(body) {
  if (writing || !requestSendPermission()) return;
  const cid = S.activeConvId;
  writing = true;
  try {
    const result = await api.post(convUrl(cid, "state"), body);
    if (cid !== S.activeConvId) return;
    // Invalidate reads that started before this write completed.
    loadSeq++;
    panel = result.state;
    editing = null;
    historyGen++;
    updateStateTab();
    render();
    if (result.changes?.length || body.turn != null) announceStateChanged();
    await Promise.all([...historyOpen].map(loadHistory));
  } catch (e) {
    toast(e.message, true);
  } finally {
    writing = false;
  }
}

/** Tell listeners (the Inspector) that a manual edit changed the branch's saved state. */
function announceStateChanged() {
  document.dispatchEvent(new CustomEvent("state-changed"));
}

function save() {
  if (!editing) return;
  const text = editing.text.trim();
  if (!text) {
    toast("The text is empty.", true);
    return;
  }
  const { fragmentId, op, entryId, turn } = editing;
  const body = { fragment_id: fragmentId, op, text, entry_id: entryId };
  // A turn is sent where it changes something: with an added entry always, with an edited one when it is another.
  const f = panel.fragments.find((x) => x.fragment_id === fragmentId);
  if (turn != null && (op === "add" || turn !== firstTurn(f, entryId))) body.turn = turn;
  applyOperation(body);
}

function deleteOrphan(fragmentId) {
  const f = panel?.fragments.find((x) => x.fragment_id === fragmentId);
  const label = f?.label || fragmentId;
  confirmDelete(
    "saved state",
    `Delete the saved state of “${esc(label)}” from this conversation, on every branch?`,
    async () => {
      if (!requestSendPermission()) return;
      try {
        await api.del(convUrl(S.activeConvId, "state", encodeURIComponent(fragmentId)));
        historyOpen.delete(fragmentId);
        await refreshState();
        announceStateChanged();
        toast("Saved state deleted");
      } catch (e) {
        toast(e.message, true);
      }
    },
  );
}

function onClick(e) {
  const target = e.target.closest("[data-state-action]");
  if (!target || target.disabled) return;
  const fragmentId = target.closest("[data-fragment-id]")?.dataset.fragmentId;
  if (!fragmentId) return;
  const entryId = target.dataset.entryId || "";
  const entries = panel?.fragments.find((f) => f.fragment_id === fragmentId)?.entries || [];
  const action = target.dataset.stateAction;
  if (ENTRY_ACTIONS.has(action)) {
    applyOperation({ fragment_id: fragmentId, op: action, entry_id: entryId });
    return;
  }
  switch (action) {
    case "history": {
      const opening = !historyOpen.has(fragmentId);
      if (opening) historyOpen.add(fragmentId);
      else historyOpen.delete(fragmentId);
      render();
      if (opening) loadHistory(fragmentId);
      break;
    }
    case "set":
      openEditor(fragmentId, "set", "", "");
      break;
    case "edit-value":
      openEditor(fragmentId, "set", "", entries[0]?.text || "");
      break;
    case "add":
      openEditor(fragmentId, "add", "", "");
      break;
    case "revise": {
      const entry = entries.find((e) => e.entry_id === entryId);
      openEditor(fragmentId, "revise", entryId, entry?.text || "", entry?.first_turn ?? null);
      break;
    }
    case "cancel":
      editing = null;
      render();
      break;
    case "save":
      save();
      break;
    case "clear":
      applyOperation({ fragment_id: fragmentId, op: "clear" });
      break;
    case "hide_all":
    case "show_all":
      applyOperation({ fragment_id: fragmentId, op: action });
      break;
    case "delete-orphan":
      deleteOrphan(fragmentId);
      break;
  }
}

function onKeydown(e) {
  if (!e.target.classList?.contains("state-editor-input")) return;
  if (e.key === "Escape") {
    e.preventDefault();
    editing = null;
    render();
  } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    save();
  }
}

function onInput(e) {
  if (!e.target.classList?.contains("state-editor-input") || !editing) return;
  editing.text = e.target.value;
  const count = e.target.closest(".state-editor")?.querySelector(".state-editor-count");
  if (count) count.textContent = `${e.target.value.length}/${panel.limits.text}`;
}

function onChange(e) {
  if (!e.target.classList?.contains("state-editor-turn-select") || !editing) return;
  editing.turn = e.target.value === "" ? null : Number(e.target.value);
}

// The cap decides what "full" means and what the list's count is shown against.
subscribe("settings", (patch) => "state_entry_cap" in patch && isShown() && refreshState());

const content = $("state-panel-content");
if (content) {
  content.addEventListener("click", onClick);
  content.addEventListener("keydown", onKeydown);
  content.addEventListener("input", onInput);
  content.addEventListener("change", onChange);
}
