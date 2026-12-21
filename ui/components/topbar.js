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

export function createTopbar({ state, sendCommand, onOpenAgents }) {
  const sectionTitle = requireEl(document, "#topbar-section-title");
  const modelBadge = requireEl(document, "#model-badge");
  const activeAgentPill = requireEl(document, "#active-agent-pill");
  const activeAgentName = requireEl(document, "#active-agent-name");
  const statusPill = requireEl(document, "#status-pill");
  const statusText = requireEl(document, "#status-text");
  const reasoningSelect = requireEl(document, "#reasoning-select");
  const globalError = requireEl(document, "#global-error");
  const globalErrorText = requireEl(document, "#global-error-text");
  const dismissErrorBtn = requireEl(document, "#dismiss-error-btn");

  function setSectionTitle(tab) {
    sectionTitle.textContent = TAB_TITLES[tab] || "Chat";
    activeAgentPill.hidden = tab !== "chat";
  }

  function setAgent(label) {
    const clean = String(label || "main").trim() || "main";
    activeAgentName.textContent = clean;
    activeAgentPill.title = `Active agent: ${clean} (click to change)`;
    activeAgentPill.setAttribute("aria-label", `Active agent: ${clean}`);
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

  activeAgentPill.addEventListener("click", () => {
    if (typeof onOpenAgents === "function") {
      onOpenAgents();
    }
  });

  reasoningSelect.addEventListener("change", () => {
    sendCommand({ type: "set_reasoning", level: reasoningSelect.value });
  });

  dismissErrorBtn.addEventListener("click", hideGlobalError);

  return {
    setSectionTitle,
    setAgent,
    setModel,
    setReasoning,
    setStatus,
    showGlobalError,
    hideGlobalError,
    syncControls,
  };
}

