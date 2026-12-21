import { requireEl } from "../../core/dom.js";
import { showInlineFeedback } from "../../core/format.js";

const AGENT_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$/;
const MAX_DISPLAY_NAME_LENGTH = 60;

function slugifyAgentId(displayName) {
  const slug = String(displayName || "")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^[-_]+|[-_]+$/g, "")
    .slice(0, 40);
  return AGENT_NAME_RE.test(slug) ? slug : "";
}

const SVG_NS = "http://www.w3.org/2000/svg";

function createSvgIcon(shapes, className = "") {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  if (className) {
    svg.setAttribute("class", className);
  }
  for (const [tag, attrs] of shapes) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) {
      el.setAttribute(key, String(value));
    }
    svg.appendChild(el);
  }
  return svg;
}

function createBotIcon() {
  return createSvgIcon([
    ["rect", { x: 4, y: 8, width: 16, height: 12, rx: 3 }],
    ["path", { d: "M12 4v4" }],
    ["circle", { cx: 9, cy: 14, r: 1 }],
    ["circle", { cx: 15, cy: 14, r: 1 }],
  ]);
}

function createCheckIcon() {
  return createSvgIcon([["polyline", { points: "20 6 9 17 4 12" }]], "btn-svg");
}

function createEditIcon() {
  return createSvgIcon(
    [
      ["path", { d: "M12 20h9" }],
      ["path", { d: "M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z" }],
    ],
    "btn-svg"
  );
}

function createTrashIcon() {
  return createSvgIcon(
    [
      ["polyline", { points: "3 6 5 6 21 6" }],
      ["path", { d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" }],
      ["path", { d: "M10 11v6" }],
      ["path", { d: "M14 11v6" }],
      ["path", { d: "M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" }],
    ],
    "btn-svg"
  );
}

export function createAgentsView({
  root,
  state,
  sendCommand,
  onHideGlobalError,
  onSyncControls,
}) {
  const agentsCountBadge = requireEl(root, "#agents-count-badge");
  const addAgentBtn = requireEl(root, "#agent-add-btn");
  const agentsFeedback = requireEl(root, "#agents-feedback");
  const agentsEmpty = requireEl(root, "#agents-empty");
  const agentsList = requireEl(root, "#agents-list");

  const modalEl = requireEl(root, "#agent-modal");
  const modalTitle = requireEl(root, "#agent-modal-title");
  const modalCloseBtn = requireEl(root, "#agent-modal-close");
  const modalCancelBtn = requireEl(root, "#agent-modal-cancel");
  const modalErrorEl = requireEl(root, "#agent-modal-error");
  const agentForm = requireEl(root, "#agent-form");
  const agentDisplayNameInput = requireEl(root, "#agent-display-name-input");
  const agentNameInput = requireEl(root, "#agent-name-input");
  const agentNameHint = requireEl(root, "#agent-name-hint");
  const agentPromptInput = requireEl(root, "#agent-prompt-input");
  const saveAgentBtn = requireEl(root, "#save-agent-btn");
  const saveActivateAgentBtn = requireEl(root, "#save-activate-agent-btn");

  let modalMode = null;
  let idManuallyEdited = false;
  let isSaving = false;
  let lastFocusedEl = null;
  let lastControlState = { locked: true, connected: false };

  function showModalError(message) {
    modalErrorEl.textContent = message;
    modalErrorEl.hidden = false;
  }

  function hideModalError() {
    modalErrorEl.hidden = true;
    modalErrorEl.textContent = "";
  }

  function syncModalControls() {
    const { locked, connected } = lastControlState;
    saveAgentBtn.disabled = !connected || isSaving;
    saveActivateAgentBtn.disabled = locked || isSaving;
    modalCloseBtn.disabled = isSaving;
    modalCancelBtn.disabled = isSaving;
  }

  function openModal(agent = null) {
    lastFocusedEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    isSaving = false;
    hideModalError();
    onHideGlobalError();

    if (agent) {
      const displayName = String(agent.display_name || agent.name || "").trim();
      modalMode = "edit";
      idManuallyEdited = true;
      modalTitle.textContent = `Edit Agent: ${displayName}`;
      agentDisplayNameInput.value = displayName;
      agentNameInput.value = agent.name;
      agentNameInput.readOnly = true;
      agentNameHint.hidden = false;
      agentPromptInput.value = agent.prompt || "";

      const alreadyActive = Boolean(agent.is_active);
      saveActivateAgentBtn.hidden = alreadyActive;
      saveAgentBtn.className = alreadyActive ? "btn btn-primary" : "btn btn-ghost";
    } else {
      modalMode = "create";
      idManuallyEdited = false;
      modalTitle.textContent = "Add Agent";
      agentDisplayNameInput.value = "";
      agentNameInput.value = "";
      agentNameInput.readOnly = false;
      agentNameHint.hidden = true;
      agentPromptInput.value = "";
      saveActivateAgentBtn.hidden = false;
      saveAgentBtn.className = "btn btn-ghost";
    }

    syncModalControls();
    modalEl.hidden = false;
    agentDisplayNameInput.focus();
  }

  function closeModal() {
    if (modalEl.hidden) {
      return;
    }
    modalEl.hidden = true;
    modalMode = null;
    idManuallyEdited = false;
    isSaving = false;
    hideModalError();

    if (lastFocusedEl && lastFocusedEl.isConnected) {
      lastFocusedEl.focus();
    }
    lastFocusedEl = null;
  }

  function render() {
    const agents = Array.isArray(state.agents) ? state.agents : [];

    agentsCountBadge.textContent = String(agents.length);

    agentsList.innerHTML = "";
    agentsEmpty.hidden = agents.length > 0;

    for (const agent of agents) {
      const displayName = String(agent.display_name || agent.name || "").trim();
      const showIdSubtitle = displayName.toLowerCase() !== String(agent.name || "").toLowerCase();

      const card = document.createElement("article");
      card.className = `agent-card${agent.is_active ? " is-active" : ""}`;

      const head = document.createElement("div");
      head.className = "agent-card-head";

      const iconWrap = document.createElement("span");
      iconWrap.className = "agent-card-icon";
      iconWrap.setAttribute("aria-hidden", "true");
      iconWrap.appendChild(createBotIcon());
      head.appendChild(iconWrap);

      if (agent.is_active || agent.is_default) {
        const badges = document.createElement("div");
        badges.className = "agent-card-badges";

        if (agent.is_active) {
          const badge = document.createElement("span");
          badge.className = "agent-active-badge";
          const dot = document.createElement("span");
          dot.className = "agent-status-dot";
          dot.setAttribute("aria-hidden", "true");
          badge.append(dot, document.createTextNode("Active"));
          badges.appendChild(badge);
        }

        if (agent.is_default) {
          const defaultBadge = document.createElement("span");
          defaultBadge.className = "agent-default-badge";
          defaultBadge.textContent = "Default";
          badges.appendChild(defaultBadge);
        }

        head.appendChild(badges);
      }

      const body = document.createElement("div");
      body.className = "agent-card-body";

      const nameEl = document.createElement("h3");
      nameEl.className = "agent-card-name";
      nameEl.textContent = displayName;
      body.appendChild(nameEl);

      if (showIdSubtitle) {
        const idEl = document.createElement("span");
        idEl.className = "agent-card-id";
        idEl.textContent = agent.name;
        body.appendChild(idEl);
      }

      const footer = document.createElement("div");
      footer.className = "agent-card-footer";

      if (agent.is_active) {
        const inUse = document.createElement("span");
        inUse.className = "agent-in-use-label";
        inUse.append(createCheckIcon(), document.createTextNode("In use"));
        footer.appendChild(inUse);
      } else {
        const useBtn = document.createElement("button");
        useBtn.className = "btn btn-primary btn-sm";
        useBtn.type = "button";
        useBtn.dataset.agentAction = "select";
        useBtn.dataset.agentName = agent.name;
        useBtn.dataset.agentLock = "true";
        useBtn.textContent = "Select";
        footer.appendChild(useBtn);
      }

      const actions = document.createElement("div");
      actions.className = "agent-card-actions";

      const editBtn = document.createElement("button");
      editBtn.className = "btn btn-ghost btn-sm";
      editBtn.type = "button";
      editBtn.dataset.agentAction = "edit";
      editBtn.dataset.agentName = agent.name;
      editBtn.append(createEditIcon(), document.createTextNode("Edit"));
      actions.appendChild(editBtn);

      if (!agent.is_default) {
        const delBtn = document.createElement("button");
        delBtn.className = "btn btn-sm agent-card-icon-btn agent-delete-btn";
        delBtn.type = "button";
        delBtn.dataset.agentAction = "delete";
        delBtn.dataset.agentName = agent.name;
        delBtn.dataset.agentLock = "true";
        delBtn.setAttribute("aria-label", `Delete ${displayName}`);
        delBtn.title = "Delete";
        delBtn.appendChild(createTrashIcon());
        actions.appendChild(delBtn);
      }

      footer.appendChild(actions);
      card.append(head, body, footer);
      agentsList.appendChild(card);
    }

    onSyncControls();
  }

  function showSavedFeedback() {
    isSaving = false;
    closeModal();
    showInlineFeedback(agentsFeedback, "Agent profile saved");
  }

  function handleSaveError(message) {
    isSaving = false;
    syncModalControls();
    if (!modalEl.hidden) {
      showModalError(message || "Failed to save agent profile.");
      return true;
    }
    return false;
  }

  function syncControls({ locked, connected }) {
    lastControlState = { locked, connected };
    if (!connected) {
      isSaving = false;
    }
    addAgentBtn.disabled = !connected;
    syncModalControls();
    for (const btn of agentsList.querySelectorAll("[data-agent-lock='true']")) {
      btn.disabled = locked;
    }
  }

  function submitAgentProfile(activate) {
    if (isSaving) {
      return;
    }
    const displayName = agentDisplayNameInput.value.trim();
    const name = agentNameInput.value.trim();
    const prompt = agentPromptInput.value.trim();

    if (!displayName) {
      showModalError("Enter an agent name.");
      agentDisplayNameInput.focus();
      return;
    }
    if (displayName.length > MAX_DISPLAY_NAME_LENGTH) {
      showModalError(`Agent name must be at most ${MAX_DISPLAY_NAME_LENGTH} characters.`);
      agentDisplayNameInput.focus();
      return;
    }
    if (!name) {
      showModalError("Enter an agent ID.");
      agentNameInput.focus();
      return;
    }
    if (!AGENT_NAME_RE.test(name)) {
      showModalError("ID must contain 1-40 Latin letters, digits, '-' or '_', and start with a letter or digit.");
      agentNameInput.focus();
      return;
    }
    if (modalMode === "create" && state.agents.some((a) => a.name === name)) {
      showModalError("An agent with this ID already exists. Edit it from the list.");
      agentNameInput.focus();
      return;
    }
    if (!prompt) {
      showModalError("Enter the agent's system prompt.");
      agentPromptInput.focus();
      return;
    }

    hideModalError();
    onHideGlobalError();
    state.pendingFeedback = "agent";
    const sent = sendCommand({
      type: "save_agent",
      name,
      display_name: displayName,
      prompt,
      activate,
    });
    if (!sent) {
      state.pendingFeedback = null;
      showModalError("No connection to the server.");
      return;
    }
    isSaving = true;
    syncModalControls();
  }

  addAgentBtn.addEventListener("click", () => openModal(null));

  modalCloseBtn.addEventListener("click", () => {
    if (!isSaving) {
      closeModal();
    }
  });

  modalCancelBtn.addEventListener("click", () => {
    if (!isSaving) {
      closeModal();
    }
  });

  modalEl.addEventListener("click", (event) => {
    if (event.target === modalEl && !isSaving) {
      closeModal();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !modalEl.hidden && !root.hidden && !isSaving) {
      closeModal();
    }
  });

  agentDisplayNameInput.addEventListener("input", () => {
    hideModalError();
    if (modalMode === "create" && !idManuallyEdited) {
      agentNameInput.value = slugifyAgentId(agentDisplayNameInput.value);
    }
  });

  agentNameInput.addEventListener("input", () => {
    hideModalError();
    if (modalMode === "create") {
      idManuallyEdited = agentNameInput.value.trim().length > 0;
    }
  });

  agentPromptInput.addEventListener("input", hideModalError);

  agentForm.addEventListener("submit", (event) => {
    event.preventDefault();
    submitAgentProfile(false);
  });

  agentForm.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      submitAgentProfile(false);
    }
  });

  saveActivateAgentBtn.addEventListener("click", () => submitAgentProfile(true));

  agentsList.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-agent-action]");
    if (!btn || btn.disabled) {
      return;
    }
    const action = btn.dataset.agentAction;
    const name = btn.dataset.agentName;
    if (action === "select") {
      onHideGlobalError();
      sendCommand({ type: "set_agent", name });
    } else if (action === "edit") {
      const found = state.agents.find((a) => a.name === name);
      if (found) {
        openModal(found);
      }
    } else if (action === "delete") {
      onHideGlobalError();
      sendCommand({ type: "delete_agent", name });
    }
  });

  return {
    render,
    showSavedFeedback,
    handleSaveError,
    syncControls,
  };
}
