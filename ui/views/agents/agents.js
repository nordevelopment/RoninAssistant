import { requireEl } from "../../core/dom.js";
import { showInlineFeedback } from "../../core/format.js";

const AGENT_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$/;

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
  const agentNameInput = requireEl(root, "#agent-name-input");
  const agentNameHint = requireEl(root, "#agent-name-hint");
  const agentPromptInput = requireEl(root, "#agent-prompt-input");
  const saveAgentBtn = requireEl(root, "#save-agent-btn");
  const saveActivateAgentBtn = requireEl(root, "#save-activate-agent-btn");

  let modalMode = null;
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
      modalMode = "edit";
      modalTitle.textContent = `Edit Agent: ${agent.name}`;
      agentNameInput.value = agent.name;
      agentNameInput.readOnly = true;
      agentNameHint.hidden = false;
      agentPromptInput.value = agent.prompt || "";

      const alreadyActive = Boolean(agent.is_active);
      saveActivateAgentBtn.hidden = alreadyActive;
      saveAgentBtn.className = alreadyActive ? "btn btn-primary" : "btn btn-ghost";
    } else {
      modalMode = "create";
      modalTitle.textContent = "Add Agent";
      agentNameInput.value = "";
      agentNameInput.readOnly = false;
      agentNameHint.hidden = true;
      agentPromptInput.value = "";
      saveActivateAgentBtn.hidden = false;
      saveAgentBtn.className = "btn btn-ghost";
    }

    syncModalControls();
    modalEl.hidden = false;

    if (agent) {
      agentPromptInput.focus();
    } else {
      agentNameInput.focus();
    }
  }

  function closeModal() {
    if (modalEl.hidden) {
      return;
    }
    modalEl.hidden = true;
    modalMode = null;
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
      const card = document.createElement("article");
      card.className = `agent-card${agent.is_active ? " is-active" : ""}`;

      const header = document.createElement("div");
      header.className = "agent-card-header";

      const titleRow = document.createElement("div");
      titleRow.className = "agent-card-title-row";
      const nameEl = document.createElement("h3");
      nameEl.className = "agent-card-name";
      nameEl.textContent = agent.name;
      titleRow.appendChild(nameEl);

      if (agent.is_active) {
        const badge = document.createElement("span");
        badge.className = "agent-active-badge";
        badge.textContent = "Active";
        titleRow.appendChild(badge);
      }

      if (agent.is_default) {
        const defaultBadge = document.createElement("span");
        defaultBadge.className = "agent-default-badge";
        defaultBadge.textContent = "Default";
        titleRow.appendChild(defaultBadge);
      }

      const actions = document.createElement("div");
      actions.className = "agent-card-actions";

      if (!agent.is_active) {
        const useBtn = document.createElement("button");
        useBtn.className = "btn btn-primary btn-sm";
        useBtn.type = "button";
        useBtn.dataset.agentAction = "select";
        useBtn.dataset.agentName = agent.name;
        useBtn.dataset.agentLock = "true";
        useBtn.textContent = "Select";
        actions.appendChild(useBtn);
      }

      const editBtn = document.createElement("button");
      editBtn.className = "btn btn-ghost btn-sm";
      editBtn.type = "button";
      editBtn.dataset.agentAction = "edit";
      editBtn.dataset.agentName = agent.name;
      editBtn.textContent = "Edit";
      actions.appendChild(editBtn);

      if (!agent.is_default) {
        const delBtn = document.createElement("button");
        delBtn.className = "btn btn-danger btn-sm";
        delBtn.type = "button";
        delBtn.dataset.agentAction = "delete";
        delBtn.dataset.agentName = agent.name;
        delBtn.dataset.agentLock = "true";
        delBtn.textContent = "Delete";
        actions.appendChild(delBtn);
      }

      header.append(titleRow, actions);
      const promptEl = document.createElement("p");
      promptEl.className = "agent-card-prompt";
      promptEl.textContent = agent.prompt || "";

      card.append(header, promptEl);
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
    const name = agentNameInput.value.trim();
    const prompt = agentPromptInput.value.trim();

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
    const sent = sendCommand({ type: "save_agent", name, prompt, activate });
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

  agentNameInput.addEventListener("input", hideModalError);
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
