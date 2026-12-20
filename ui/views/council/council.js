import { requireEl } from "../../core/dom.js";
import { formatDuration, formatTimestamp, showInlineFeedback } from "../../core/format.js";
import { renderMarkdown } from "../../core/markdown.js";

const STAGE_ORDER = ["opinion", "debate", "summary"];
const STATUS_LABELS = {
  running: "Council in progress...",
  completed: "Completed",
  cancelled: "Stopped",
  error: "Error",
};

function getInitial(name) {
  const trimmed = String(name || "").trim();
  return trimmed ? trimmed[0].toUpperCase() : "?";
}

function entryKey(stage, speakerId) {
  return `${stage}:${speakerId}`;
}

export function createCouncilView({
  root,
  state,
  sendCommand,
  onShowGlobalError,
  onHideGlobalError,
}) {
  const councilForm = requireEl(root, "#council-form");
  const questionInput = requireEl(root, "#council-question-input");
  const selectedCountEl = requireEl(root, "#council-selected-count");
  const managePersonasBtn = requireEl(root, "#council-manage-personas-btn");
  const participantsPicker = requireEl(root, "#council-participants-picker");
  const modelHintEl = requireEl(root, "#council-model-hint");
  const startBtn = requireEl(root, "#council-start-btn");
  const cancelBtn = requireEl(root, "#council-cancel-btn");

  const historyCountEl = requireEl(root, "#council-history-count");
  const historyEmptyEl = requireEl(root, "#council-history-empty");
  const historyListEl = requireEl(root, "#council-history-list");

  const emptyStateEl = requireEl(root, "#council-empty-state");
  const detailViewEl = requireEl(root, "#council-detail-view");
  const statusBadgeEl = requireEl(root, "#council-status-badge");
  const deleteActiveBtn = requireEl(root, "#council-delete-active-btn");
  const activeQuestionEl = requireEl(root, "#council-active-question");
  const tableAvatarsEl = requireEl(root, "#council-table-avatars");
  const stepperEl = requireEl(root, "#council-stepper");
  const inlineErrorEl = requireEl(root, "#council-inline-error");
  const stageSections = {
    opinion: requireEl(root, "#council-stage-opinion"),
    debate: requireEl(root, "#council-stage-debate"),
    summary: requireEl(root, "#council-stage-summary"),
  };
  const stageContainers = {
    opinion: requireEl(root, "#council-opinion-cards"),
    debate: requireEl(root, "#council-debate-cards"),
    summary: requireEl(root, "#council-summary-cards"),
  };
  const statsFooterEl = requireEl(root, "#council-stats-footer");

  // Personas modal elements
  const personasModal = requireEl(root, "#council-personas-modal");
  const modalCloseBtn = requireEl(root, "#council-modal-close-btn");
  const newPersonaBtn = requireEl(root, "#council-new-persona-btn");
  const personasManageList = requireEl(root, "#council-personas-manage-list");
  const personaForm = requireEl(root, "#council-persona-form");
  const personaIdInput = requireEl(root, "#council-persona-id");
  const personaNameInput = requireEl(root, "#council-persona-name");
  const personaRoleInput = requireEl(root, "#council-persona-role");
  const personaModelInput = requireEl(root, "#council-persona-model");
  const personaDefaultModelHint = requireEl(root, "#council-persona-default-model-hint");
  const colorPickerEl = requireEl(root, "#council-color-picker");
  const personaPromptInput = requireEl(root, "#council-persona-prompt");
  const savePersonaBtn = requireEl(root, "#council-save-persona-btn");
  const deletePersonaBtn = requireEl(root, "#council-delete-persona-btn");
  const personaFeedbackEl = requireEl(root, "#council-persona-feedback");

  let selectedIds = [];
  let moderatorId = "";
  let editingPersonaId = "";
  let selectedColor = "blue";
  let activeCouncil = null;
  const entryDomMap = new Map();

  function getDefaultModel() {
    return state.councilDefaultModel || (state.settings && state.settings.model) || "";
  }

  function isCouncilRunning() {
    return Boolean(state.runningCouncilId);
  }

  function reconcileSelection() {
    const validIds = new Set(state.councilPersonas.map((p) => p.id));
    selectedIds = selectedIds.filter((id) => validIds.has(id));
    if (selectedIds.length < 2 && state.councilPersonas.length > 0) {
      selectedIds = state.councilPersonas.slice(0, Math.min(3, state.councilPersonas.length)).map((p) => p.id);
    }
    if (!moderatorId || !selectedIds.includes(moderatorId)) {
      moderatorId = selectedIds[0] || "";
    }
  }

  function renderParticipantsPicker() {
    reconcileSelection();
    const personas = state.councilPersonas;
    const defaultModel = getDefaultModel();
    const running = isCouncilRunning();

    selectedCountEl.textContent = `${selectedIds.length} of ${personas.length}`;
    participantsPicker.innerHTML = "";

    const effectiveModels = new Set();
    for (const persona of personas) {
      const isSelected = selectedIds.includes(persona.id);
      const isModerator = isSelected && moderatorId === persona.id;
      const customModel = (persona.model || "").trim();
      const effectiveModel = customModel || defaultModel || "default";
      if (isSelected) {
        effectiveModels.add(effectiveModel);
      }

      const row = document.createElement("div");
      row.className = `council-participant-row${isSelected ? " is-selected" : ""}`;
      row.dataset.color = persona.color || "blue";

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "council-participant-toggle";
      toggleBtn.dataset.togglePersonaId = persona.id;
      toggleBtn.setAttribute("aria-pressed", String(isSelected));
      toggleBtn.disabled = running;

      const avatar = document.createElement("span");
      avatar.className = "council-avatar";
      avatar.textContent = getInitial(persona.name);

      const meta = document.createElement("span");
      meta.className = "council-participant-meta";

      const nameEl = document.createElement("span");
      nameEl.className = "council-participant-name";
      nameEl.textContent = `${persona.name} · ${persona.role}`;

      const subEl = document.createElement("span");
      subEl.className = "council-participant-sub";
      subEl.textContent = customModel ? `Model: ${customModel}` : `Model: ${effectiveModel} (shared)`;

      meta.append(nameEl, subEl);
      toggleBtn.append(avatar, meta);

      const modBtn = document.createElement("button");
      modBtn.type = "button";
      modBtn.className = `council-moderator-btn${isModerator ? " is-moderator" : ""}`;
      modBtn.dataset.moderatorPersonaId = persona.id;
      modBtn.disabled = running || !isSelected;
      modBtn.title = isModerator ? "This persona summarizes the council" : "Set as council moderator";
      modBtn.textContent = isModerator ? "Moderator" : "Summary";

      row.append(toggleBtn, modBtn);
      participantsPicker.appendChild(row);
    }

    if (personas.length === 0) {
      modelHintEl.textContent = "Loading personas...";
    } else if (effectiveModels.size > 1) {
      modelHintEl.textContent =
        "Different models are at the table: both personas and LLMs are debating.";
    } else {
      modelHintEl.textContent =
        "Everyone is using the same model right now. Set a custom model in \"Manage personas\" to compare different LLMs.";
    }

    syncControls();
  }

  function renderHistory() {
    const items = state.councils;
    historyCountEl.textContent = String(items.length);
    historyEmptyEl.hidden = items.length > 0;
    historyListEl.innerHTML = "";

    const activeId = activeCouncil ? activeCouncil.id : "";
    const runningId = state.runningCouncilId || "";

    for (const item of items) {
      const li = document.createElement("li");
      li.className = `council-history-item${item.id === activeId ? " is-active" : ""}`;

      const selBtn = document.createElement("button");
      selBtn.type = "button";
      selBtn.className = "council-history-select";
      selBtn.dataset.councilSelectId = item.id;

      const qSpan = document.createElement("span");
      qSpan.className = "council-history-question";
      qSpan.textContent = item.question;

      const meta = document.createElement("span");
      meta.className = "council-history-meta";
      const statusText = STATUS_LABELS[item.status] || item.status;
      const count = Array.isArray(item.participants) ? item.participants.length : 0;
      meta.textContent = `${formatTimestamp(item.created_at)} · ${count} members · ${statusText}`;

      selBtn.append(qSpan, meta);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "council-history-delete";
      delBtn.dataset.councilDeleteId = item.id;
      delBtn.disabled = item.id === runningId || !state.connected;
      delBtn.title = "Delete council";
      delBtn.setAttribute("aria-label", `Delete council ${item.question}`);
      delBtn.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<polyline points="3 6 5 6 21 6" />' +
        '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />' +
        '<path d="M10 11v6" />' +
        '<path d="M14 11v6" />' +
        '<path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />' +
        "</svg>";

      li.append(selBtn, delBtn);
      historyListEl.appendChild(li);
    }
  }

  function updateStepper(council) {
    const stageIdx = STAGE_ORDER.indexOf(council.current_stage);
    const isCompleted = council.status === "completed" || council.current_stage === "done";
    const isFailed = council.status === "error" || council.status === "cancelled";

    for (const stepEl of stepperEl.querySelectorAll("[data-stage-step]")) {
      const stepStage = stepEl.dataset.stageStep;
      const idx = STAGE_ORDER.indexOf(stepStage);
      stepEl.classList.remove("is-active", "is-done", "is-error");

      if (isCompleted) {
        stepEl.classList.add("is-done");
      } else if (isFailed) {
        if (idx < stageIdx) {
          stepEl.classList.add("is-done");
        } else if (idx === stageIdx) {
          stepEl.classList.add("is-error");
        }
      } else if (council.status === "running") {
        if (idx < stageIdx) {
          stepEl.classList.add("is-done");
        } else if (idx === stageIdx) {
          stepEl.classList.add("is-active");
        }
      }
    }
  }

  function createEntryCard(entry, { isModeratorSummary = false } = {}) {
    const card = document.createElement("article");
    const isStreaming = entry.status === "streaming";
    const isError = entry.status === "error";
    card.className = [
      "council-entry-card",
      isSummaryClass(entry.stage, isModeratorSummary),
      isStreaming ? "is-streaming" : "",
      isError ? "is-error" : "",
    ]
      .filter(Boolean)
      .join(" ");
    card.dataset.color = entry.speaker_color || "blue";

    const head = document.createElement("div");
    head.className = "council-entry-head";

    const speaker = document.createElement("div");
    speaker.className = "council-entry-speaker";

    const avatar = document.createElement("span");
    avatar.className = "council-avatar";
    avatar.textContent = getInitial(entry.speaker_name);

    const textWrap = document.createElement("div");
    textWrap.className = "council-entry-speaker-text";

    const nameEl = document.createElement("span");
    nameEl.className = "council-entry-name";
    nameEl.textContent = entry.speaker_name;

    const roleEl = document.createElement("span");
    roleEl.className = "council-entry-role";
    roleEl.textContent = entry.stage === "summary" ? "moderator" : entry.speaker_role;

    textWrap.append(nameEl, roleEl);
    speaker.append(avatar, textWrap);

    const badges = document.createElement("div");
    badges.className = "council-entry-badges";

    const streamIndicator = document.createElement("span");
    streamIndicator.className = "council-streaming-indicator";
    streamIndicator.textContent = "writing...";
    streamIndicator.hidden = !isStreaming;

    const modelBadge = document.createElement("span");
    modelBadge.className = "council-entry-model";
    modelBadge.textContent = entry.model || "";

    badges.append(streamIndicator, modelBadge);
    head.append(speaker, badges);

    const body = document.createElement("div");
    body.className = "council-entry-body markdown-body";

    updateEntryBody(body, entry);

    card.append(head, body);
    return { card, body, streamIndicator };
  }

  function isSummaryClass(stage, isModeratorSummary) {
    return stage === "summary" || isModeratorSummary ? "is-summary" : "";
  }

  function updateEntryBody(bodyEl, entry) {
    if (entry.status === "error") {
      bodyEl.innerHTML = "";
      const err = document.createElement("div");
      err.className = "council-entry-error-text";
      err.textContent = `Response error: ${entry.error || "Unknown error"}`;
      bodyEl.appendChild(err);
      return;
    }
    if (entry.content) {
      bodyEl.innerHTML = renderMarkdown(entry.content);
      return;
    }
    if (entry.status === "streaming") {
      bodyEl.innerHTML = `<span class="council-entry-placeholder">Formulating response...</span>`;
      return;
    }
    bodyEl.innerHTML = "";
  }

  function renderCouncilHeader(council) {
    activeQuestionEl.textContent = council.question;
    statusBadgeEl.textContent = STATUS_LABELS[council.status] || council.status;
    statusBadgeEl.className = `council-status-badge is-${council.status}`;

    tableAvatarsEl.innerHTML = "";
    const participants = Array.isArray(council.participants) ? council.participants : [];
    for (const p of participants) {
      const seat = document.createElement("div");
      seat.className = "council-seat-card";
      seat.dataset.color = p.color || "blue";

      const avatar = document.createElement("span");
      avatar.className = "council-avatar council-avatar-lg";
      avatar.textContent = getInitial(p.name);

      const info = document.createElement("div");
      info.className = "council-seat-info";

      const nameRow = document.createElement("div");
      nameRow.className = "council-seat-name-row";

      const nameEl = document.createElement("span");
      nameEl.className = "council-seat-name";
      nameEl.textContent = p.name;
      nameRow.appendChild(nameEl);

      if (p.id === council.moderator_id) {
        const modTag = document.createElement("span");
        modTag.className = "council-moderator-tag";
        modTag.textContent = "moderator";
        nameRow.appendChild(modTag);
      }

      const roleEl = document.createElement("span");
      roleEl.className = "council-seat-role";
      roleEl.textContent = p.role;

      const modelEl = document.createElement("span");
      modelEl.className = "council-seat-model";
      modelEl.textContent = p.effective_model || p.model || "";
      modelEl.title = p.effective_model || p.model || "";

      info.append(nameRow, roleEl, modelEl);
      seat.append(avatar, info);
      tableAvatarsEl.appendChild(seat);
    }

    updateStepper(council);

    if (council.error && council.status !== "completed") {
      inlineErrorEl.textContent = council.error;
      inlineErrorEl.hidden = false;
    } else {
      inlineErrorEl.hidden = true;
      inlineErrorEl.textContent = "";
    }
  }

  function renderStatsFooter(council) {
    const stats = council.stats || {};
    const parts = [];
    if (typeof stats.elapsed === "number") {
      parts.push(`Time: ${formatDuration(stats.elapsed)}`);
    }
    if (typeof stats.total_tokens === "number" && stats.total_tokens > 0) {
      parts.push(`Tokens: ${stats.total_tokens}`);
    }
    if (typeof stats.cost === "number") {
      parts.push(`Cost: $${stats.cost.toFixed(4)}`);
    }
    if (parts.length > 0) {
      statsFooterEl.textContent = parts.join(" · ");
      statsFooterEl.hidden = false;
    } else {
      statsFooterEl.hidden = true;
      statsFooterEl.textContent = "";
    }
  }

  function renderFullCouncil(council) {
    activeCouncil = council;
    entryDomMap.clear();

    if (!council) {
      emptyStateEl.hidden = false;
      detailViewEl.hidden = true;
      renderHistory();
      syncControls();
      return;
    }

    emptyStateEl.hidden = true;
    detailViewEl.hidden = false;
    renderCouncilHeader(council);

    for (const stage of STAGE_ORDER) {
      stageContainers[stage].innerHTML = "";
      stageSections[stage].hidden = true;
    }

    const entries = Array.isArray(council.entries) ? council.entries : [];
    for (const entry of entries) {
      if (!stageContainers[entry.stage]) {
        continue;
      }
      stageSections[entry.stage].hidden = false;
      const dom = createEntryCard(entry, { isModeratorSummary: entry.stage === "summary" });
      stageContainers[entry.stage].appendChild(dom.card);
      entryDomMap.set(entryKey(entry.stage, entry.speaker_id), { entry, ...dom });
    }

    renderStatsFooter(council);
    renderHistory();
    syncControls();
  }

  function ensureLiveEntry(event) {
    if (!activeCouncil || activeCouncil.id !== event.council_id) {
      return null;
    }
    const key = entryKey(event.stage, event.speaker_id);
    const existing = entryDomMap.get(key);
    if (existing) {
      return existing;
    }
    if (!stageContainers[event.stage]) {
      return null;
    }
    const entry = {
      council_id: event.council_id,
      stage: event.stage,
      speaker_id: event.speaker_id,
      speaker_name: event.speaker_name || event.speaker_id,
      speaker_role: event.speaker_role || "",
      speaker_color: event.speaker_color || "blue",
      model: event.model || "",
      content: "",
      status: "streaming",
      error: null,
      seq: typeof event.seq === "number" ? event.seq : 0,
    };
    if (!Array.isArray(activeCouncil.entries)) {
      activeCouncil.entries = [];
    }
    activeCouncil.entries.push(entry);
    stageSections[event.stage].hidden = false;
    const dom = createEntryCard(entry, { isModeratorSummary: event.stage === "summary" });
    stageContainers[event.stage].appendChild(dom.card);
    const record = { entry, ...dom };
    entryDomMap.set(key, record);
    return record;
  }

  // Personas modal management
  function setSelectedColor(color) {
    selectedColor = color || "blue";
    for (const btn of colorPickerEl.querySelectorAll("[data-color-choice]")) {
      btn.classList.toggle("is-selected", btn.dataset.colorChoice === selectedColor);
    }
  }

  function loadPersonaIntoForm(persona) {
    const defaultModel = getDefaultModel();
    personaDefaultModelHint.textContent = defaultModel
      ? `If left empty, the connected model is used: ${defaultModel}`
      : "If left empty, the currently connected model is used.";

    if (!persona) {
      editingPersonaId = "";
      personaIdInput.value = "";
      personaNameInput.value = "";
      personaRoleInput.value = "";
      personaModelInput.value = "";
      personaPromptInput.value = "";
      setSelectedColor("blue");
      deletePersonaBtn.hidden = true;
    } else {
      editingPersonaId = persona.id;
      personaIdInput.value = persona.id;
      personaNameInput.value = persona.name || "";
      personaRoleInput.value = persona.role || "";
      personaModelInput.value = persona.model || "";
      personaPromptInput.value = persona.prompt || "";
      setSelectedColor(persona.color || "blue");
      deletePersonaBtn.hidden = state.councilPersonas.length <= 2;
    }
    renderManagePersonasList();
  }

  function renderManagePersonasList() {
    personasManageList.innerHTML = "";
    const defaultModel = getDefaultModel();

    for (const persona of state.councilPersonas) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `council-manage-item${persona.id === editingPersonaId ? " is-editing" : ""}`;
      btn.dataset.color = persona.color || "blue";
      btn.dataset.editPersonaId = persona.id;

      const avatar = document.createElement("span");
      avatar.className = "council-avatar";
      avatar.textContent = getInitial(persona.name);

      const meta = document.createElement("span");
      meta.className = "council-participant-meta";

      const nameEl = document.createElement("span");
      nameEl.className = "council-participant-name";
      nameEl.textContent = `${persona.name} · ${persona.role}`;

      const subEl = document.createElement("span");
      subEl.className = "council-participant-sub";
      const customModel = (persona.model || "").trim();
      subEl.textContent = customModel || `Default (${defaultModel || "shared"})`;

      meta.append(nameEl, subEl);
      btn.append(avatar, meta);
      personasManageList.appendChild(btn);
    }

    if (editingPersonaId) {
      deletePersonaBtn.hidden = state.councilPersonas.length <= 2;
    }
  }

  function openPersonasModal() {
    personasModal.hidden = false;
    const current =
      state.councilPersonas.find((p) => p.id === editingPersonaId) ||
      state.councilPersonas[0] ||
      null;
    loadPersonaIntoForm(current);
    personaNameInput.focus();
  }

  function closePersonasModal() {
    personasModal.hidden = true;
  }

  function syncControls() {
    const connected = state.connected;
    const running = isCouncilRunning();
    const activeIsRunning = Boolean(activeCouncil && activeCouncil.id === state.runningCouncilId);
    startBtn.hidden = running;
    cancelBtn.hidden = !running;
    startBtn.disabled = !connected || selectedIds.length < 2;
    cancelBtn.disabled = !connected;
    questionInput.disabled = !connected || running;
    managePersonasBtn.disabled = !connected;
    savePersonaBtn.disabled = !connected;
    deletePersonaBtn.disabled = !connected || running;
    deleteActiveBtn.hidden = !activeCouncil;
    deleteActiveBtn.disabled = !connected || !activeCouncil || activeIsRunning;
  }

  function requestDeleteCouncil(cid) {
    if (!cid || cid === state.runningCouncilId || !state.connected) {
      return;
    }
    onHideGlobalError();
    sendCommand({ type: "delete_council", council_id: cid });
    if (activeCouncil && activeCouncil.id === cid) {
      renderFullCouncil(null);
    }
  }

  // Event listeners
  questionInput.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      councilForm.requestSubmit();
    }
  });

  participantsPicker.addEventListener("click", (event) => {
    const modBtn = event.target.closest("[data-moderator-persona-id]");
    if (modBtn) {
      const pid = modBtn.dataset.moderatorPersonaId;
      if (pid && selectedIds.includes(pid)) {
        moderatorId = pid;
        renderParticipantsPicker();
      }
      return;
    }
    const toggleBtn = event.target.closest("[data-toggle-persona-id]");
    if (!toggleBtn) {
      return;
    }
    const pid = toggleBtn.dataset.togglePersonaId;
    if (!pid) {
      return;
    }
    if (selectedIds.includes(pid)) {
      if (selectedIds.length <= 2) {
        onShowGlobalError("A council requires at least 2 participants.");
        return;
      }
      selectedIds = selectedIds.filter((id) => id !== pid);
      if (moderatorId === pid) {
        moderatorId = selectedIds[0] || "";
      }
    } else {
      if (selectedIds.length >= 6) {
        onShowGlobalError("Maximum 6 participants at the table.");
        return;
      }
      selectedIds = [...selectedIds, pid];
      if (!moderatorId) {
        moderatorId = pid;
      }
    }
    onHideGlobalError();
    renderParticipantsPicker();
  });

  councilForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (isCouncilRunning()) {
      return;
    }
    const question = questionInput.value.trim();
    if (!question) {
      onShowGlobalError("Enter a question for the council.");
      return;
    }
    if (selectedIds.length < 2) {
      onShowGlobalError("Select at least 2 council participants.");
      return;
    }
    onHideGlobalError();
    sendCommand({
      type: "start_council",
      question,
      persona_ids: selectedIds,
      moderator_id: moderatorId || selectedIds[0],
    });
  });

  cancelBtn.addEventListener("click", () => {
    sendCommand({ type: "cancel_council" });
  });

  deleteActiveBtn.addEventListener("click", () => {
    if (activeCouncil) {
      requestDeleteCouncil(activeCouncil.id);
    }
  });

  historyListEl.addEventListener("click", (event) => {
    const delBtn = event.target.closest("[data-council-delete-id]");
    if (delBtn) {
      requestDeleteCouncil(delBtn.dataset.councilDeleteId);
      return;
    }
    const selBtn = event.target.closest("[data-council-select-id]");
    if (selBtn) {
      const cid = selBtn.dataset.councilSelectId;
      if (cid) {
        sendCommand({ type: "get_council", council_id: cid });
      }
    }
  });

  // Modal interactions
  managePersonasBtn.addEventListener("click", openPersonasModal);
  modalCloseBtn.addEventListener("click", closePersonasModal);
  personasModal.addEventListener("click", (event) => {
    if (event.target === personasModal) {
      closePersonasModal();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !personasModal.hidden) {
      closePersonasModal();
    }
  });

  newPersonaBtn.addEventListener("click", () => {
    loadPersonaIntoForm(null);
    personaNameInput.focus();
  });

  personasManageList.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-edit-persona-id]");
    if (!btn) {
      return;
    }
    const found = state.councilPersonas.find((p) => p.id === btn.dataset.editPersonaId);
    if (found) {
      loadPersonaIntoForm(found);
    }
  });

  colorPickerEl.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-color-choice]");
    if (btn) {
      setSelectedColor(btn.dataset.colorChoice);
    }
  });

  personaForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const name = personaNameInput.value.trim();
    const role = personaRoleInput.value.trim();
    const prompt = personaPromptInput.value.trim();
    const model = personaModelInput.value.trim();
    if (!name || !role || !prompt) {
      onShowGlobalError("Fill in the persona's name, role, and personality.");
      return;
    }
    onHideGlobalError();
    sendCommand({
      type: "save_council_persona",
      id: personaIdInput.value.trim() || null,
      name,
      role,
      model,
      color: selectedColor,
      prompt,
    });
  });

  deletePersonaBtn.addEventListener("click", () => {
    const pid = personaIdInput.value.trim();
    if (!pid) {
      return;
    }
    onHideGlobalError();
    sendCommand({ type: "delete_council_persona", id: pid });
    loadPersonaIntoForm(null);
  });

  // Public handlers called from app.js
  function renderPersonas() {
    renderParticipantsPicker();
    if (!personasModal.hidden) {
      const current = editingPersonaId
        ? state.councilPersonas.find((p) => p.id === editingPersonaId)
        : null;
      if (editingPersonaId && !current) {
        loadPersonaIntoForm(state.councilPersonas[0] || null);
      } else {
        renderManagePersonasList();
        const defaultModel = getDefaultModel();
        personaDefaultModelHint.textContent = defaultModel
          ? `If left empty, the connected model is used: ${defaultModel}`
          : "If left empty, the currently connected model is used.";
      }
    }
  }

  function handlePersonaSaved(persona) {
    if (persona) {
      loadPersonaIntoForm(persona);
    }
    showInlineFeedback(personaFeedbackEl, "Persona saved");
  }

  function handleCouncilsList() {
    renderHistory();
    syncControls();
    // Auto-select latest council if nothing is shown yet
    if (!activeCouncil && state.councils.length > 0 && state.connected) {
      sendCommand({ type: "get_council", council_id: state.councils[0].id });
    }
  }

  function handleCouncilDetail(council) {
    renderFullCouncil(council);
  }

  function handleCouncilStarted(council) {
    state.runningCouncilId = council.id;
    renderFullCouncil(council);
    renderParticipantsPicker();
  }

  function handleCouncilStage(event) {
    if (!activeCouncil || activeCouncil.id !== event.council_id) {
      return;
    }
    activeCouncil.current_stage = event.stage;
    updateStepper(activeCouncil);
    if (stageSections[event.stage]) {
      stageSections[event.stage].hidden = false;
    }
  }

  function handleCouncilEntryStart(event) {
    ensureLiveEntry(event);
  }

  function handleCouncilToken(event) {
    const record = ensureLiveEntry(event);
    if (!record) {
      return;
    }
    record.entry.content += event.text || "";
    record.entry.status = "streaming";
    record.body.innerHTML = renderMarkdown(record.entry.content);
  }

  function handleCouncilEntryDone(event) {
    const incoming = event.entry;
    if (!incoming || !activeCouncil || activeCouncil.id !== event.council_id) {
      return;
    }
    const record = ensureLiveEntry(incoming);
    if (!record) {
      return;
    }
    Object.assign(record.entry, incoming);
    record.card.classList.remove("is-streaming");
    if (incoming.status === "error") {
      record.card.classList.add("is-error");
    }
    record.streamIndicator.hidden = true;
    updateEntryBody(record.body, record.entry);
  }

  function handleCouncilDone(council) {
    state.runningCouncilId = null;
    if (!activeCouncil || activeCouncil.id === council.id) {
      renderFullCouncil(council);
    }
    renderParticipantsPicker();
  }

  function handleCouncilError(event) {
    if (activeCouncil && event.council_id && activeCouncil.id === event.council_id) {
      inlineErrorEl.textContent = event.error || "Council execution error";
      inlineErrorEl.hidden = false;
    } else if (event.error) {
      onShowGlobalError(event.error);
    }
  }

  return {
    renderPersonas,
    handlePersonaSaved,
    handleCouncilsList,
    handleCouncilDetail,
    handleCouncilStarted,
    handleCouncilStage,
    handleCouncilEntryStart,
    handleCouncilToken,
    handleCouncilEntryDone,
    handleCouncilDone,
    handleCouncilError,
    syncControls,
  };
}
