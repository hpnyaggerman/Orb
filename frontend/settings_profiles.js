// The profile picker of the Endpoints panel. A profile is a chat endpoint with a name. This module renders one lane's picker
// row and asks for a profile's name; it keeps no state, settings_models.js hands it the rows and acts on the choice.
import { closeModal, showModal } from "./modal.js";
import { $, esc, escAttr, toast } from "./utils.js";

export function profileLabel(endpoint) {
  if (endpoint.name) return endpoint.name;
  try {
    return new URL(endpoint.url).host || endpoint.url;
  } catch (_e) {
    return endpoint.url;
  }
}

export function profilePickerHtml(lane, label, endpoints, selectedId) {
  const options = endpoints
    .map((e) => `<option value="${e.id}"${e.id === selectedId ? " selected" : ""}>${esc(profileLabel(e))}</option>`)
    .join("");
  // A lane without a profile of its own shows a placeholder, so that picking the first profile still fires a change.
  const none = selectedId == null ? '<option value="" selected disabled>Choose a profile</option>' : "";
  const unset = selectedId == null ? " disabled" : "";
  const last = endpoints.length < 2 || selectedId == null ? " disabled" : "";
  return `<div class="field"><label>${esc(label)}</label>
    <div class="ep-profile-row" style="display:flex;gap:6px">
      <select data-profile-lane="${lane}" data-wf-action="models:selectProfile" data-wf-on="change" style="flex:1">${none}${options}</select>
      <button type="button" class="btn btn-sm" data-wf-action="models:newProfile" data-lane="${lane}" title="New profile, copied from this one"${unset}>New</button>
      <button type="button" class="btn btn-sm" data-wf-action="models:renameProfile" data-lane="${lane}"${unset}>Rename</button>
      <button type="button" class="btn btn-sm" data-wf-action="models:deleteProfile" data-lane="${lane}"${last}>Delete</button>
    </div>
  </div>`;
}

// Ask for a profile's name; *onOk* receives the trimmed name and returns once it has acted on it.
export function askProfileName({ title, hint = "", value = "", confirmText }, onOk) {
  showModal(`
    <h2>${esc(title)}</h2>
    <div class="field">
      <label>Name${hint ? ` <span style="font-size:10px;color:var(--text-muted)">(${esc(hint)})</span>` : ""}</label>
      <input id="profile-name-inp" value="${escAttr(value)}" placeholder="e.g. Local Gemma" autocomplete="off">
    </div>
    <div class="modal-actions">
      <button class="btn" id="profile-name-cancel">Cancel</button>
      <button class="btn btn-accent" id="profile-name-ok">${esc(confirmText)}</button>
    </div>`);
  const input = $("profile-name-inp");
  const submit = async () => {
    const name = input.value.trim();
    if (!name) {
      toast("Name is required", true);
      return;
    }
    await onOk(name);
    closeModal();
  };
  $("profile-name-cancel").addEventListener("click", closeModal);
  $("profile-name-ok").addEventListener("click", submit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") submit();
  });
  setTimeout(() => {
    input.focus();
    input.select();
  }, 50);
}
