import { showToast } from "./feedback.js";
import { createSelectSurface } from "./select-surface.js";
import { createProperties } from "./properties.js";
import { createConfirmation } from "./confirmation.js";
import { configurationControls, providerOperation, recoverControlFocus } from "./control-policy.js";
const byId = (id) => document.getElementById(id);
const surface = byId("awareness");
const selects = createSelectSurface(surface);
const properties = createProperties(surface);
const ui = Object.freeze({
  saveButton: byId("save-pref"),
  reloadButton: byId("reload-pref"),
  commit: byId("configuration-commit"),
  commitStatus: byId("commit-status"),
  note: byId("pref-note"),
  status: byId("pref-status"),
  providerCount: byId("provider-count"),
  providerGrid: byId("provider-grid"),
  providerSearch: byId("provider-search"),
  providerKindFilter: byId("provider-kind-filter"),
  providerStatusFilter: byId("provider-status-filter"),
  providerEditorView: byId("provider-editor"),
  providerForm: byId("provider-editor-form"),
  providerTitle: byId("provider-editor-title"),
  providerId: byId("provider-id"),
  providerName: byId("provider-name"),
  providerKind: byId("provider-kind"),
  providerRoute: byId("provider-route"),
  providerApiKey: byId("provider-api-key"),
  providerApiKeyStatus: byId("provider-api-key-status"),
  saveProviderButton: byId("save-provider"),
  deleteProviderButton: byId("delete-provider"),
  cancelProviderEditorButton: byId("cancel-provider-editor"),
  confirmDialog: byId("confirm-dialog"),
});
let prefState = {providers: [], provider_kinds: [], hosted_tools: {groups: {}}};
let loaded = false;
let operation = null;
let committedTools = null;
let committedService = null;
const providerEditor = {
  id: "",
  clearApiKey: false,
  apiKeyMaskActive: false,
  idTouched: false,
};
const confirmation = createConfirmation(ui.confirmDialog);
const requestConfirmation = confirmation.request;
const providerRows = new Map();
let overviewScroll = 0;
let editorBaseline = "";
const motion = matchMedia("(prefers-reduced-motion: reduce)");


function escapeHtml(value){
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll("\"", "&quot;")
    .replaceAll("'", "&#39;");
}

function shellMessage(kind){
  const dict = {
    reloaded: ["Reloaded", "Local settings loaded."],
    load_failed: ["Load Failed", "Unable to load local settings."],
    saved: ["Saved", "Local settings saved."]
  };
  return dict[kind] || ["Notice", ""];
}


function setMessage(text, kind = "") {
  ui.note.textContent = text === ui.status.textContent ? "" : text;
  ui.note.className = kind ? `note ${kind}` : "note";
  surface.dataset.feedback = kind;
}

// One action owner follows navigation without duplicating buttons or drafts.
export function placeConfigurationCommit(domain){
  const heading=domain?byId(domain)?.querySelector(".branch-heading"):null;
  const target=heading||byId("configuration-home");
  if(ui.commit.parentElement!==target)target.append(ui.commit);
}

function updateDirty() {
  const tools = collectPref(), service = collectServiceConfig();
  const toolsDirty = loaded && committedTools !== JSON.stringify(tools);
  const serviceDirty = loaded && committedService !== JSON.stringify(service);
  const dirty = toolsDirty || serviceDirty;
  // Optical state is a projection of visible drafts, never of stale snapshots.
  for(const [key,value] of Object.entries({dirty,toolsDirty,serviceDirty,perfEngine:tools.hosted_tools.groups.perf_engine,sandboxCloud:tools.hosted_tools.groups.sandbox_cloud,serviceState:service.domain?"custom":"default"})){
    if(surface.dataset[key]!==String(value))surface.dataset[key]=String(value);
  }
  const validDomain = serviceDomainValid();
  if(surface.dataset.serviceInvalid!==String(!validDomain))surface.dataset.serviceInvalid = String(!validDomain);
  const mode = !loaded ? "Checking" : !validDomain ? "Invalid HTTP(S) URL" : (service.domain ? "Custom" : "Built-in") + (serviceDirty ? " · draft" : "");
  if(byId("service-mode").textContent!==mode)byId("service-mode").textContent=mode;
  byId("service-domain").setAttribute("aria-invalid", String(!validDomain));
  const editing = !ui.providerEditorView.hidden;
  const controls=configurationControls({loaded,operation,editing,dirty,validDomain});
  ui.saveButton.disabled=!controls.save;
  ui.reloadButton.disabled=!controls.reload;
  ui.commit.hidden=!dirty&&operation!=="save";
  const pending=toolsDirty&&serviceDirty?"Service + Tools":serviceDirty?"Service":"Tools";
  const commitStatus=operation==="save"?"Saving…":!validDomain?"Invalid URL":editing?"Close model editor":surface.dataset.feedback==="err"?"Retry · "+pending:pending+" draft";
  if(ui.commitStatus.textContent!==commitStatus)ui.commitStatus.textContent=commitStatus;
  for(const control of [byId("add-provider"),byId("provider-search-toggle"),byId("provider-filter-toggle"),ui.providerSearch,ui.providerKindFilter,ui.providerStatusFilter])control.disabled=!controls.browse;
  byId("provider-search-toggle").dataset.filtered=String(Boolean(ui.providerSearch.value.trim()));
  byId("provider-filter-toggle").dataset.filtered=String(Boolean(ui.providerKindFilter.value||ui.providerStatusFilter.value));
  for(const id of ["service-domain","service-built-in","service-custom","hosted-tools-perf-engine","hosted-tools-sandbox-cloud"])byId(id).disabled=!controls.drafts;
  for(const button of document.querySelectorAll("[data-clear-target]")){
    button.disabled=button.closest("#provider-editor")?!controls.editor:!controls.drafts;
  }
  for(const button of ui.providerGrid.querySelectorAll("[data-provider-action]"))button.disabled=!controls.browse;
  for(const field of ui.providerForm.querySelectorAll("input, select")){
    field.disabled=!controls.editor||(field===ui.providerId&&Boolean(providerEditor.id));
  }
  for(const button of [ui.saveProviderButton,ui.deleteProviderButton,ui.cancelProviderEditorButton])button.disabled=!controls.editor;
  selects.sync(); properties.sync();
  const custom=Boolean(service.domain)||byId("service-domain-trigger").getAttribute("aria-expanded")==="true";
  byId("service-built-in").setAttribute("aria-pressed",String(!custom));
  byId("service-custom").setAttribute("aria-pressed",String(custom));
  byId("service-address-property").hidden=!custom;
}

// A single operation owns all disabled states, feedback and navigation locks.
export function providerWritePending(){return providerOperation(operation);}
function setOperation(next,initiating=null){
  const wasProvider=providerWritePending();
  operation=next;
  surface.dataset.configBusy=String(operation!==null);
  for(const [button,kind] of [[ui.saveButton,"save"],[ui.reloadButton,"load"],[ui.saveProviderButton,"provider-save"],[ui.deleteProviderButton,"provider-delete"]]){
    button.setAttribute("aria-busy",String(operation===kind));
  }
  // Preserve labels and dimensions; only the operation owner shows progress.
  for(const button of ui.providerGrid.querySelectorAll('[data-provider-action="activate"]')){
    button.setAttribute("aria-busy",String(operation==="activate"&&button===initiating));
  }
  updateDirty();
  if(wasProvider!==providerWritePending())surface.dispatchEvent(new Event("provider-write-change"));
}

function resetProviderEditor() {
  providerEditor.id = "";
  providerEditor.clearApiKey = false;
  providerEditor.apiKeyMaskActive = false;
  providerEditor.idTouched = false;
}

function fieldValue(id, value) {
  const target = byId(id);
  if (target) target.value = value || "";
}

function fieldInputValue(id) {
  const target = byId(id);
  return target ? target.value.trim() : "";
}

function fieldSelectValue(id, fallback = "") {
  const target = byId(id);
  return target ? target.value : fallback;
}

function checkboxValue(id) {
  const target = byId(id);
  return Boolean(target && target.checked);
}

function setCheckboxValue(id, value) {
  const target = byId(id);
  if (target) target.checked = Boolean(value);
}

function providerIdFromName(value) {
  return String(value || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function routeLabel(route) {
  return ({
    responses: "Responses",
    chat_completions: "Chat Completions",
    messages: "Messages"
  })[route] || route;
}

function kindMeta(kind) {
  return (prefState.provider_kinds || []).find((item) => item.value === kind) || {
    value: kind || "openai",
    label: kind || "OpenAI",
    routes: ["responses"]
  };
}

function endpointLabel(baseUrl) {
  if (!baseUrl) return "Default endpoint";
  try {
    return new URL(baseUrl).host || baseUrl;
  } catch (_error) {
    return baseUrl;
  }
}

function renderProviders() {
  if (!ui.providerEditorView.hidden) return;
  const providers = Array.isArray(prefState.providers) ? prefState.providers : [];
  const query = ui.providerSearch.value.trim().toLocaleLowerCase();
  const kind = ui.providerKindFilter.value;
  const status = ui.providerStatusFilter.value;
  const visibleProviders = providers.filter((provider) => {
    const meta = kindMeta(provider.kind);
    const searchText = [
      provider.name,
      provider.id,
      provider.model,
      provider.base_url,
      provider.route,
      meta.label,
    ].join(" ").toLocaleLowerCase();
    const kindMatches = !kind || provider.kind === kind;
    const statusMatches = (
      !status
      || (status === "active" && provider.active)
      || (status === "ready" && provider.ready && !provider.active)
      || (status === "incomplete" && !provider.ready)
    );
    return kindMatches && statusMatches && (!query || searchText.includes(query));
  }).sort((left, right) => {
    const leftName = left.name || left.id || "";
    const rightName = right.name || right.id || "";
    return leftName.localeCompare(rightName, undefined, {numeric: true, sensitivity: "base"});
  });

  const filtered = visibleProviders.length !== providers.length;
  ui.providerCount.textContent = filtered
    ? `${visibleProviders.length} / ${providers.length} profiles`
    : `${providers.length} ${providers.length === 1 ? "profile" : "profiles"}`;

  const visibleIds = new Set(visibleProviders.map(provider => provider.id));
  const allIds = new Set(providers.map(provider => provider.id));
  for (const [id, row] of providerRows) {
    if (visibleIds.has(id)) continue;
    providerRows.delete(id);
    // Search/filter is immediate; only confirmed deletion dissolves a synapse.
    if (allIds.has(id) || motion.matches || !row.animate) row.remove();
    else {
      row.inert = true;
      row.setAttribute("aria-hidden", "true");
      row.animate([{opacity:1,transform:"scale(1)"},{opacity:0,transform:"scale(.92)"}],
        {duration:180,easing:"ease-out",fill:"forwards"}).finished.then(()=>row.remove(),()=>row.remove());
    }
  }
  const empty = byId("provider-empty");
  empty.hidden = visibleProviders.length !== 0;
  empty.textContent = providers.length ? "No matches" : "No providers";
  let previous = null;
  for (const provider of visibleProviders) {
    let row = providerRows.get(provider.id);
    const created = !row;
    if (!row) {
      row = document.createElement("article");
      row.className = "provider-row";
      row.dataset.providerId = provider.id;
      providerRows.set(provider.id,row);
    }
    const displayName = provider.name || provider.id;
    const meta = kindMeta(provider.kind);
    const state = provider.active ? (provider.ready ? "active" : "active-incomplete") : provider.ready ? "ready" : "incomplete";
    const label = provider.active ? (provider.ready ? "Active" : "Active · incomplete") : provider.ready ? "Ready" : "Incomplete";
    const signature = JSON.stringify([displayName,provider.model,provider.route,provider.reasoning_effort,provider.base_url,provider.api_key_configured,state,meta.label]);
    if (row.dataset.signature !== signature) {
      const action = row.contains(document.activeElement) ? document.activeElement.dataset.providerAction : "";
      row.dataset.signature = signature;
      const detail = [meta.label, routeLabel(provider.route), provider.reasoning_effort || "medium", provider.api_key_configured ? "Key set" : "No key"].join(" · ");
      const status = provider.active || !provider.ready
        ? `<span class="synapse-state" title="${escapeHtml(label)}"><i aria-hidden="true"></i>${escapeHtml(label)}</span>`
        : `<button type="button" class="synapse-use" data-provider-action="activate" data-provider-id="${escapeHtml(provider.id)}" aria-label="Use ${escapeHtml(displayName)}" title="Ready · use this model">Use</button>`;
      row.innerHTML = `
        <button type="button" class="provider-synapse" data-provider-action="edit" data-provider-id="${escapeHtml(provider.id)}" aria-label="Edit ${escapeHtml(displayName)}">
          <span class="synapse-orb" aria-hidden="true"><i></i><i></i><i></i></span>
          <span class="synapse-identity">
            <strong title="${escapeHtml(displayName)}">${escapeHtml(displayName)}</strong>
            <small title="${escapeHtml(provider.model || "Model not configured")}">${escapeHtml(provider.model || "No model")}</small>
            <small class="synapse-detail" title="${escapeHtml(detail + " · " + endpointLabel(provider.base_url))}">${escapeHtml([meta.label,routeLabel(provider.route)].join(" · "))}</small>
          </span>
        </button>
        ${status}`;
      if (action && row.isConnected) {
        const next = row.querySelector('[data-provider-action="'+action+'"]');
        (next && !next.disabled ? next : row.querySelector(".provider-synapse"))?.focus({preventScroll:true});
      }
    }
    row.dataset.active = String(Boolean(provider.active));
    row.dataset.state = state;
    const next = previous ? previous.nextElementSibling : ui.providerGrid.firstElementChild;
    if (next !== row) ui.providerGrid.insertBefore(row,next);
    previous = row;
    if (created && !motion.matches && row.animate) row.animate(
      [{opacity:0,transform:"translateY(5px) scale(.96)"},{opacity:1,transform:"translateY(0) scale(1)"}],
      {duration:260,easing:"cubic-bezier(.2,.75,.2,1)"});
  }
  updateDirty();
}

function hostedToolsConfig(data) {
  const groups = data?.hosted_tools?.groups || {};
  return {
    groups  : {
      perf_engine   : groups.perf_engine === true,
      sandbox_cloud : groups.sandbox_cloud === true
    }
  };
}

function syncFieldState(input) {
  if (!input) return;
  const filled = Boolean(input.value && String(input.value).trim());
  const clearable = input.closest(".clearable-input");
  if (clearable) clearable.dataset.filled = String(filled);
}

function syncFieldStates() {
  document.querySelectorAll(".field input, .pair-item input").forEach((input) => {
    syncFieldState(input);
  });
}

function applyPref(data, preserveTools = false) {
  const preserveDraft = preserveTools && loaded && committedTools !== JSON.stringify(collectPref());
  prefState = data;
  const active = (data.providers || []).find(provider => provider.active);
  surface.dataset.modelState = active?.ready ? "ready" : active ? "incomplete" : "empty";
  if (surface.dataset.activeProvider !== (active?.id || "")) surface.dataset.activeProvider = active?.id || "";
  byId("active-model").textContent = active?.model || active?.name || document.title;
  const hostedTools = hostedToolsConfig(data);

  if (!preserveDraft) {
    setCheckboxValue("hosted-tools-perf-engine", hostedTools.groups.perf_engine);
    setCheckboxValue("hosted-tools-sandbox-cloud", hostedTools.groups.sandbox_cloud);
  }
  committedTools = JSON.stringify({hosted_tools: hostedTools});
  populateProviderFilters();
  renderProviders();
  if(!ui.providerEditorView.hidden)updateDirty();
  syncFieldStates();
}

function applyServiceConfig(data) {
  fieldValue("service-domain", data.domain || "");
  committedService = JSON.stringify(collectServiceConfig());
  updateDirty();
  syncFieldStates();
}

function collectPref() {
  return {
    hosted_tools : {
      groups  : {
        perf_engine   : checkboxValue("hosted-tools-perf-engine"),
        sandbox_cloud : checkboxValue("hosted-tools-sandbox-cloud")
      }
    }
  };
}

function serviceDomainValid() {
  const domain = fieldInputValue("service-domain");
  if (!domain) return true;
  if (!/^https?:\/\/[^/\s]+/i.test(domain) || /[\s\\]/.test(domain)) return false;
  try {
    const url = new URL(domain);
    return ["http:", "https:"].includes(url.protocol) && Boolean(url.hostname) && !url.username && !url.password;
  } catch { return false; }
}

function normalizeServiceDomain(value) {
  return value.trim().replace(/\/+$/, "");
}

function collectServiceConfig() {
  const domain=fieldInputValue("service-domain");
  // Preserve invalid drafts for validation; only valid addresses canonicalize.
  return {domain:serviceDomainValid()?normalizeServiceDomain(domain):domain};
}

function populateProviderKinds(selectedKind = "openai") {
  const kinds = Array.isArray(prefState.provider_kinds) ? prefState.provider_kinds : [];
  ui.providerKind.innerHTML = kinds.map((item) => `<option value="${escapeHtml(item.value)}">${escapeHtml(item.label)}</option>`).join("");
  ui.providerKind.value = kinds.some((item) => item.value === selectedKind) ? selectedKind : (kinds[0]?.value || "openai");
}

function populateProviderFilters() {
  const current = ui.providerKindFilter.value;
  const kinds = Array.isArray(prefState.provider_kinds) ? prefState.provider_kinds : [];
  ui.providerKindFilter.innerHTML = [
    `<option value="">All types</option>`,
    ...kinds.map((item) => `<option value="${escapeHtml(item.value)}">${escapeHtml(item.label)}</option>`),
  ].join("");
  ui.providerKindFilter.value = kinds.some((item) => item.value === current) ? current : "";
  selects.sync(); properties.sync();
}

function populateProviderRoutes(selectedRoute = "") {
  const kind = fieldSelectValue("provider-kind", "openai");
  const routes = kindMeta(kind).routes || ["responses"];
  const current = selectedRoute || ui.providerRoute.value;
  ui.providerRoute.innerHTML = routes.map((route) => `<option value="${escapeHtml(route)}">${escapeHtml(routeLabel(route))}</option>`).join("");
  ui.providerRoute.value = routes.includes(current) ? current : routes[0];
  selects.sync(); properties.sync();
}

function currentProvider() {
  return (prefState.providers || []).find((item) => item.id === providerEditor.id) || null;
}

function syncApiKeyInputState() {
  const hasInput = Boolean(ui.providerApiKey.value.trim() && !providerEditor.apiKeyMaskActive);
  ui.providerApiKey.placeholder = providerEditor.apiKeyMaskActive ? "" : "Enter API key";
  if (providerEditor.apiKeyMaskActive) {
    ui.providerApiKeyStatus.textContent = "Configured · enter to replace";
  } else if (hasInput) {
    ui.providerApiKeyStatus.textContent = currentProvider() ? "Will replace current key" : "Will be configured";
  } else if (providerEditor.clearApiKey) {
    ui.providerApiKeyStatus.textContent = "Will be cleared on save";
  } else {
    ui.providerApiKeyStatus.textContent = "Not configured";
  }
  syncFieldState(ui.providerApiKey);
  properties.sync();
}

function openProviderEditor(providerId = "") {
  if (!loaded || operation || !ui.providerEditorView.hidden) return;
  const provider = (prefState.providers || []).find((item) => item.id === providerId) || null;
  resetProviderEditor();
  providerEditor.id = provider?.id || "";
  providerEditor.apiKeyMaskActive = Boolean(provider?.api_key_configured);
  ui.providerTitle.textContent = provider ? "Edit Provider" : "Add Provider";
  fieldValue("provider-id", provider?.id || "");
  fieldValue("provider-name", provider?.name || "");
  populateProviderKinds(provider?.kind || "openai");
  populateProviderRoutes(provider?.route || "");
  fieldValue("provider-model", provider?.model || "");
  fieldValue("provider-effort", provider?.reasoning_effort || "medium");
  fieldValue("provider-api-key", providerEditor.apiKeyMaskActive ? "********" : "");
  fieldValue("provider-base-url", provider?.base_url || "");
  fieldValue("provider-context-window", provider?.model_context_window ?? "");
  fieldValue("provider-image-input", String(provider?.image_input ?? "auto"));
  fieldValue("provider-apply-patch", String(provider?.apply_patch ?? "auto"));
  fieldValue("provider-compact-limit", provider?.model_auto_compact_token_limit ?? "");
  syncCapacitySummary();
  ui.deleteProviderButton.hidden = !provider;
  const models=byId("models");
  overviewScroll=models.querySelector(".branch-content").scrollTop;
  selects.close();
  byId("provider-overview").hidden=true;
  byId("provider-overview").inert=true;
  models.dataset.editing="true";
  editorBaseline = JSON.stringify(collectProvider());
  ui.providerEditorView.hidden = false;
  ui.providerEditorView.inert = false;
  updateDirty();
  properties.resetModel(!provider);
  if(!provider)properties.open("provider-name");
  else ui.providerEditorView.querySelector("[data-property-group=identity]").focus({preventScroll:true});
  ui.providerEditorView.querySelector(".provider-editor-body").scrollTop=0;
  syncFieldStates();
  syncApiKeyInputState();
}

function finishProviderEditor(restoreFocus = true, focusId = providerEditor.id) {
  if (ui.providerEditorView.hidden) return;
  selects.close();properties.resetModel();
  ui.providerEditorView.inert = true;
  ui.providerEditorView.hidden = true;
  ui.providerForm.reset();
  fieldValue("provider-api-key", "");
  properties.sync();
  editorBaseline = "";
  delete byId("models").dataset.editing;
  byId("provider-overview").hidden=false;
  byId("provider-overview").inert=false;
  resetProviderEditor();
  renderProviders();
  byId("models").querySelector(".branch-content").scrollTop=overviewScroll;
  if (restoreFocus && !byId("models").hidden) {
    // Restore focus after mutation lock is released.
    queueMicrotask(() => {
      if (!ui.providerEditorView.hidden || byId("models").hidden || byId("models").inert) return;
      const target=providerRows.get(focusId)?.querySelector(".provider-synapse") || byId("add-provider");
      recoverControlFocus(target,document,ui.providerEditorView);
    });
  }
}

export async function requestCloseProviderEditor(restoreFocus = true) {
  if (ui.providerEditorView.hidden) return true;
  if (providerWritePending() || confirmation.pending) return false;
  if (JSON.stringify(collectProvider()) !== editorBaseline) {
    const confirmed = await requestConfirmation({
      title:"Discard provider changes?",
      message:"Unsaved changes will be lost.",
      target:fieldInputValue("provider-name") || "Provider",
      confirmLabel:"Discard"
    });
    if (!confirmed || providerWritePending() || ui.providerEditorView.hidden) return false;
  }
  finishProviderEditor(restoreFocus);
  return true;
}

function syncCapacitySummary() {
  const context = fieldInputValue("provider-context-window");
  const compaction = fieldInputValue("provider-compact-limit");
  const values = [];
  if (context) values.push(Number(context).toLocaleString() + " context");
  if (compaction) values.push(Number(compaction).toLocaleString() + " compact");
  byId("capacity-summary").textContent = values.join(" · ") || "Server defaults";
  properties.sync();
}

function optionalCapability(id) {
  const value = fieldSelectValue(id, "auto");
  return value === "auto" ? null : value === "true";
}

function collectProvider() {
  return {
    id: fieldInputValue("provider-id"),
    name: fieldInputValue("provider-name"),
    kind: fieldSelectValue("provider-kind", "openai"),
    model: fieldInputValue("provider-model"),
    route: fieldSelectValue("provider-route", "responses"),
    reasoning_effort: fieldSelectValue("provider-effort", "medium"),
    image_input: optionalCapability("provider-image-input"),
    apply_patch: optionalCapability("provider-apply-patch"),
    api_key: providerEditor.apiKeyMaskActive ? "" : fieldInputValue("provider-api-key"),
    clear_api_key: providerEditor.clearApiKey,
    base_url: fieldInputValue("provider-base-url"),
    model_context_window: fieldInputValue("provider-context-window") === "" ? null : Number(fieldInputValue("provider-context-window")),
    model_auto_compact_token_limit: fieldInputValue("provider-compact-limit") === "" ? null : Number(fieldInputValue("provider-compact-limit"))
  };
}

async function providerRequest(url, options) {
  if (!loaded) throw new Error("Load configuration first.");
  const data = await requestData(url, options, "Provider update failed.");
  applyPref(data, true);
}

async function requestData(url, options = {}, fallbackMessage = "Request failed.") {
  const response = await fetch(url, {...options,cache:"no-store",signal:AbortSignal.timeout(15000)});
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload || payload.ok !== true || !payload.data || typeof payload.data !== "object" || Array.isArray(payload.data)) {
    throw new Error(typeof payload?.detail==="string"?payload.detail:fallbackMessage);
  }
  const data = payload.data;
  if (url.startsWith("/api/pref") && (!Array.isArray(data.providers) || !Array.isArray(data.provider_kinds) || !data.hosted_tools?.groups)) {
    throw new Error("Invalid preference snapshot. Reload to verify configuration.");
  }
  if (url === "/api/service-config" && typeof data.domain !== "string") {
    throw new Error("Invalid service snapshot. Reload to verify configuration.");
  }
  return data;
}

async function saveProvider(event) {
  event.preventDefault();
  if (operation || !loaded || ui.providerEditorView.hidden || confirmation.pending) return;
  const invalid=[...ui.providerForm.elements].find(field=>field.willValidate&&!field.validity.valid);
  if(invalid){properties.open(invalid.id);invalid.reportValidity();return;}
  const initiating=document.activeElement;
  properties.close();
  const data = collectProvider();
  const creating = !providerEditor.id;
  const url = creating ? "/api/pref/providers" : `/api/pref/providers/${encodeURIComponent(providerEditor.id)}`;
  setOperation("provider-save");
  try {
    await providerRequest(url, {
      method: creating ? "POST" : "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(data)
    });
    finishProviderEditor(true,data.id);
    setMessage("Provider Profile saved.", "ok");
    showToast("Provider Saved", `${data.name || data.id} saved.`, "ok");
  } catch (error) {
    setMessage(error.message || "Unable to save Provider Profile.", "err");
    showToast("Save Failed", error.message || "Unable to save Provider Profile.", "err");
  } finally {
    setOperation(null);
    if(!ui.providerEditorView.hidden)recoverControlFocus(initiating);
  }
}

async function activateProvider(providerId) {
  if (operation || !loaded || !ui.providerEditorView.hidden) return;
  const hadFocus=providerRows.get(providerId)?.contains(document.activeElement);
  setOperation("activate",providerRows.get(providerId)?.querySelector('[data-provider-action="activate"]'));
  try {
    await providerRequest("/api/pref/active-provider", {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({provider: providerId})
    });
    setMessage(`Active Provider changed to ${providerId}.`, "ok");
    showToast("Provider Selected", `${providerId} will be used for the next request.`, "ok");
  } catch (error) {
    setMessage(error.message || "Unable to select Provider.", "err");
    showToast("Selection Failed", error.message || "Unable to select Provider.", "err");
  } finally {
    setOperation(null);
    if(hadFocus&&!byId("models").hidden&&!byId("models").inert&&ui.providerEditorView.hidden&&
      (document.activeElement===document.body||providerRows.get(providerId)?.contains(document.activeElement))){
      (providerRows.get(providerId)?.querySelector(".provider-synapse")||byId("add-provider")).focus({preventScroll:true});
    }
  }
}

async function deleteProvider() {
  if (!providerEditor.id || operation || confirmation.pending) return;
  const initiating=ui.deleteProviderButton;
  const providerId = providerEditor.id;
  const provider = currentProvider();
  const confirmed = await requestConfirmation({
    title: "Delete provider?",
    message: "This removes the Provider Profile from local configuration. This action cannot be undone.",
    target: provider?.name && provider.name !== providerId
      ? `${provider.name} · ${providerId}`
      : providerId,
    confirmLabel: "Delete Provider",
  });
  if (!confirmed || providerEditor.id !== providerId) return;
  if (operation) return;
  setOperation("provider-delete");
  try {
    await providerRequest(`/api/pref/providers/${encodeURIComponent(providerId)}`, {method: "DELETE"});
    finishProviderEditor();
    setMessage("Provider Profile deleted.", "ok");
    showToast("Provider Deleted", "Local configuration updated.", "ok");
  } catch (error) {
    setMessage(error.message || "Unable to delete Provider Profile.", "err");
    showToast("Delete Failed", error.message || "Unable to delete Provider Profile.", "err");
  } finally {
    setOperation(null);
    if(!ui.providerEditorView.hidden)recoverControlFocus(initiating);
  }
}

async function loadPref(options = {}) {
  const {silent = false} = options;
  if (operation || !ui.providerEditorView.hidden) return;
  if (loaded && surface.dataset.dirty === "true") {
    if (!await requestConfirmation({title:"Discard changes?",message:"Reload replaces unsaved service and tool settings.",target:"Local configuration",confirmLabel:"Reload"})) return;
  }
  if (operation || !ui.providerEditorView.hidden) return;
  const initiating=document.activeElement===ui.reloadButton?ui.reloadButton:null;
  setOperation("load");
  setMessage("Loading local preferences...");
  try {
    const pref = await requestData(
      "/api/pref",
      {cache: "no-store"},
      "Unable to load preferences.",
    );
    const service = await requestData(
      "/api/service-config",
      {cache: "no-store"},
      "Unable to load service configuration.",
    );
    applyPref(pref);
    applyServiceConfig(service);
    loaded = true;

    ui.status.textContent = "Local configuration loaded.";
    setMessage("Local configuration loaded.", "");
    if (!silent) {
      const [title, detail] = shellMessage("reloaded");
      showToast(title, detail, "ok");
    }
  } catch (_err) {
    ui.status.textContent = silent ? "Local configuration pending." : "Local configuration unavailable.";
    setMessage(
      "Unable to load local configuration. Reload to retry.",
      "err"
    );
    if (!silent) {
      const [title, detail] = shellMessage("load_failed");
      showToast(title, detail, "err");
    }
  } finally { setOperation(null); recoverControlFocus(initiating); }
}

async function savePref() {
  if (!loaded || operation || !ui.providerEditorView.hidden || !serviceDomainValid() || ui.saveButton.disabled) return;
  const initiating=document.activeElement===ui.saveButton?ui.saveButton:null;
  const tools = collectPref(), service = collectServiceConfig();
  const saveTools = committedTools !== JSON.stringify(tools);
  const saveService = committedService !== JSON.stringify(service);
  let confirmed = 0;
  setOperation("save");
  setMessage("Saving local configuration...");
  try {
    if (saveTools) {
      const result = await requestData("/api/pref", {
        method: "PUT",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(tools)
      }, "Unable to save preferences.");
      applyPref(result);
      confirmed++;
    }
    if (saveService) {
      const result = await requestData("/api/service-config", {
        method: "PUT",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(service)
      }, "Unable to save service configuration.");
      if (normalizeServiceDomain(result.domain)!==service.domain) {
        throw new Error("Saved service domain does not match the requested value. Check configuration overrides or retry.");
      }
      applyServiceConfig(result);
      confirmed++;
    }
    ui.status.textContent = "Local configuration saved.";
    setMessage("Local configuration saved.", "ok");
    const [title, detail] = shellMessage("saved");
    showToast(title, detail, "ok");
  } catch (error) {
    ui.status.textContent = confirmed ? "Configuration partly saved." : "Configuration save unconfirmed.";
    const detail=error.message || "Check configuration before retrying.";
    setMessage(confirmed ? "Confirmed changes retained. "+detail : detail, "err");
    showToast("Save incomplete", detail, "err");
  } finally {
    setOperation(null);
    if(initiating){
      const fallback=ui.commit.closest(".branch-heading")||surface.querySelector(".core");
      recoverControlFocus(ui.commit.hidden?fallback:ui.saveButton,document,ui.commit);
    }
  }
}

function selectServiceRoute(custom){
  const input=byId("service-domain");
  if(input.disabled)return;
  if(custom){
    byId("service-address-property").hidden=false;
    properties.open("service-domain");
  }else{
    properties.close();
    input.value="";
    input.dispatchEvent(new Event("input",{bubbles:true}));
  }
  updateDirty();
}
byId("service-built-in").addEventListener("click",()=>selectServiceRoute(false));
byId("service-custom").addEventListener("click",()=>selectServiceRoute(true));
surface.addEventListener("property-change",event=>{
  if(event.detail.id==="service-domain")updateDirty();
});
ui.saveButton.addEventListener("click", savePref);
ui.reloadButton.addEventListener("click", () => loadPref());
byId("add-provider").addEventListener("click", () => openProviderEditor());
// Disclosures own presentation only. Closing never changes the filter values.
for(const kind of ["search","filter"]){
  const toggle=byId("provider-"+kind+"-toggle"),panel=byId("provider-"+kind+"-panel");
  function setOpen(open,restore=false){
    if(!open)selects.close();
    panel.hidden=!open;panel.inert=!open;
    toggle.setAttribute("aria-expanded",String(open));
    if(restore&&!toggle.disabled)toggle.focus({preventScroll:true});
    if(open&&kind==="search")ui.providerSearch.focus({preventScroll:true});
  }
  panel.inert=true;
  toggle.addEventListener("click",()=>setOpen(panel.hidden));
  panel.addEventListener("keydown",event=>{
    if(event.key!=="Escape"||event.defaultPrevented||event.isComposing)return;
    event.preventDefault();event.stopPropagation();setOpen(false,true);
  });
}
ui.providerSearch.addEventListener("input", renderProviders);
ui.providerKindFilter.addEventListener("change", renderProviders);
ui.providerStatusFilter.addEventListener("change", renderProviders);
ui.providerGrid.addEventListener("click", (event) => {
  const action = event.target.closest("[data-provider-action]");
  if (!action) return;
  const providerId = action.dataset.providerId || "";
  if (action.dataset.providerAction === "edit") openProviderEditor(providerId);
  if (action.dataset.providerAction === "activate") activateProvider(providerId);
});
ui.providerForm.noValidate=true;
ui.providerForm.addEventListener("submit", saveProvider);
ui.providerForm.addEventListener("invalid", (event) => {
  const label = event.target.labels?.[0]?.textContent?.trim() || "Required field";
  showToast("Check Provider", `${label}: ${event.target.validationMessage}`, "err");
}, true);
ui.providerKind.addEventListener("change", () => populateProviderRoutes());
ui.providerName.addEventListener("input", (event) => {
  if (!providerEditor.id && !providerEditor.idTouched) {
    fieldValue("provider-id", providerIdFromName(event.target.value));
    syncFieldState(ui.providerId);properties.sync();
  }
});
ui.providerId.addEventListener("input", () => {
  providerEditor.idTouched = true;
});
ui.providerApiKey.addEventListener("focus", () => {
  if (providerEditor.apiKeyMaskActive) ui.providerApiKey.select();
});
ui.providerApiKey.addEventListener("pointerup", (event) => {
  if (!providerEditor.apiKeyMaskActive) return;
  event.preventDefault();
  ui.providerApiKey.select();
});
ui.providerApiKey.addEventListener("beforeinput", () => {
  if (providerEditor.apiKeyMaskActive) ui.providerApiKey.select();
});
ui.providerApiKey.addEventListener("input", (event) => {
  if (providerEditor.apiKeyMaskActive) {
    providerEditor.apiKeyMaskActive = false;
    providerEditor.clearApiKey = !event.target.value.trim();
  } else if (event.target.value.trim()) {
    providerEditor.clearApiKey = false;
  } else {
    providerEditor.clearApiKey = Boolean(currentProvider()?.api_key_configured);
  }
  syncApiKeyInputState();
});
document.querySelectorAll("[data-clear-target]").forEach((button) => {
  button.addEventListener("click", () => {
    const input = byId(button.dataset.clearTarget || "");
    if (!input || input.disabled || button.disabled) return;
    input.value = "";
    if (input === ui.providerApiKey) {
      providerEditor.apiKeyMaskActive = false;
      providerEditor.clearApiKey = Boolean(currentProvider()?.api_key_configured);
      syncApiKeyInputState();
    } else {
      input.dispatchEvent(new Event("input", {bubbles: true}));
    }
    input.focus();
  });
});
ui.deleteProviderButton.addEventListener("click", deleteProvider);
ui.cancelProviderEditorButton.addEventListener("click", () => requestCloseProviderEditor());
ui.providerEditorView.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !confirmation.pending) {
    event.preventDefault(); event.stopPropagation(); requestCloseProviderEditor();
  }
});
document.querySelectorAll(".field input, .pair-item input").forEach((input) => {
  input.addEventListener("input", () => syncFieldState(input));
  input.addEventListener("blur", () => syncFieldState(input));
});
for (const id of ["service-domain", "hosted-tools-perf-engine", "hosted-tools-sandbox-cloud"]) {
  byId(id).addEventListener(id==="service-domain"?"input":"change", updateDirty);
}
for (const id of ["provider-context-window", "provider-compact-limit"]) byId(id).addEventListener("input", syncCapacitySummary);
syncFieldStates();
updateDirty();
loadPref({silent: true});
