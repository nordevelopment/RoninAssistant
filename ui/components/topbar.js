import { requireEl } from "../core/dom.js";

const TAB_TITLES = {
  chat: "Chat",
  council: "AI Council",
  podcasts: "Podcasts",
  tasks: "Tasks",
  agents: "Agents",
  memory: "Memory",
  settings: "Settings",
};

export function createTopbar({ state, sendCommand }) {
  const sectionTitle = requireEl(document, "#topbar-section-title");
  const modelBadge = requireEl(document, "#model-badge");
  const statusPill = requireEl(document, "#status-pill");
  const statusText = requireEl(document, "#status-text");
  const reasoningSelect = requireEl(document, "#reasoning-select");
  const globalError = requireEl(document, "#global-error");
  const globalErrorText = requireEl(document, "#global-error-text");
  const dismissErrorBtn = requireEl(document, "#dismiss-error-btn");

  function setSectionTitle(tab) {
    sectionTitle.textContent = TAB_TITLES[tab] || "Chat";
  }

  function setModel(modelName) {
    modelBadge.textContent = modelName;
  }

  function setReasoning(level) {
    reasoningSelect.value = level;
  }

  function setStatus(kind, label) {
    state.status = kind;
    statusPill.className = `status-pill status-${kind}`;
    statusText.textContent = label;
  }

  function showGlobalError(message) {
    globalErrorText.textContent = message;
    globalError.hidden = false;
  }

  function hideGlobalError() {
    globalError.hidden = true;
    globalErrorText.textContent = "";
  }

  function syncControls(locked) {
    reasoningSelect.disabled = locked;
  }

  reasoningSelect.addEventListener("change", () => {
    sendCommand({ type: "set_reasoning", level: reasoningSelect.value });
  });

  dismissErrorBtn.addEventListener("click", hideGlobalError);

  return {
    setSectionTitle,
    setModel,
    setReasoning,
    setStatus,
    showGlobalError,
    hideGlobalError,
    syncControls,
  };
}

