import { requireEl } from "../../core/dom.js";
import { showInlineFeedback } from "../../core/format.js";

export function createSettingsView({
  root,
  state,
  sendCommand,
  onShowGlobalError,
  onHideGlobalError,
}) {
  const settingsForm = requireEl(root, "#settings-form");
  const settingModelInput = requireEl(root, "#setting-model-input");
  const settingReasoningSelect = requireEl(root, "#setting-reasoning-select");
  const settingTemperatureInput = requireEl(root, "#setting-temperature-input");
  const settingMaxRoundsInput = requireEl(root, "#setting-max-rounds-input");
  const settingMaxHistoryInput = requireEl(root, "#setting-max-history-input");
  const saveSettingsBtn = requireEl(root, "#save-settings-btn");
  const settingsFeedback = requireEl(root, "#settings-feedback");
  const envAgentName = requireEl(root, "#env-agent-name");
  const envWorkspace = requireEl(root, "#env-workspace");
  const envApiUrl = requireEl(root, "#env-api-url");

  const toolsCountBadge = requireEl(root, "#tools-count-badge");
  const toolsEmpty = requireEl(root, "#tools-empty");
  const toolsList = requireEl(root, "#tools-list");

  function render() {
    const s = state.settings;
    if (!s) {
      return;
    }
    const tools = Array.isArray(state.tools) ? state.tools : [];
    settingModelInput.value = s.model || "";
    settingReasoningSelect.value = s.reasoning_level || "medium";
    settingTemperatureInput.value = String(typeof s.temperature === "number" ? s.temperature : 0.2);
    settingMaxRoundsInput.value = String(typeof s.max_tool_rounds === "number" ? s.max_tool_rounds : 6);
    settingMaxHistoryInput.value = String(typeof s.max_history_turns === "number" ? s.max_history_turns : 40);
    envAgentName.textContent = state.activeAgent || "main";
    envWorkspace.textContent = s.workspace || "—";
    envApiUrl.textContent = s.api_url || "—";

    toolsList.innerHTML = "";
    toolsEmpty.hidden = tools.length > 0;

    toolsCountBadge.textContent = String(tools.length);

    for (const tool of tools) {
      const li = document.createElement("li");
      li.className = "tool-item";
      const head = document.createElement("div");
      head.className = "tool-item-head";
      const nameEl = document.createElement("span");
      nameEl.className = "tool-item-name";
      nameEl.textContent = tool.name;
      head.appendChild(nameEl);
      if (tool.requires_confirm) {
        const tag = document.createElement("span");
        tag.className = "tool-confirm-tag";
        tag.textContent = "Confirmation";
        head.appendChild(tag);
      }
      const descEl = document.createElement("p");
      descEl.className = "tool-item-desc";
      descEl.textContent = tool.description || "";
      li.append(head, descEl);
      toolsList.appendChild(li);
    }


  }

  function setActiveAgentName(name) {
    envAgentName.textContent = name;
  }

  function setReasoningLevel(level) {
    settingReasoningSelect.value = level;
  }

  function showSavedFeedback() {
    showInlineFeedback(settingsFeedback, "Settings saved");
  }

  function syncControls(locked) {
    saveSettingsBtn.disabled = locked;
  }

  settingsForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const model = settingModelInput.value.trim();
    const reasoningLevel = settingReasoningSelect.value;
    const temperature = Number(settingTemperatureInput.value);
    const maxToolRounds = Number(settingMaxRoundsInput.value);
    const maxHistoryTurns = Number(settingMaxHistoryInput.value);
    if (!model) {
      onShowGlobalError("Please enter a model.");
      return;
    }
    onHideGlobalError();
    state.pendingFeedback = "settings";
    sendCommand({
      type: "update_settings",
      model,
      reasoning_level: reasoningLevel,
      temperature,
      max_tool_rounds: maxToolRounds,
      max_history_turns: maxHistoryTurns,
    });
  });

  return {
    render,
    setActiveAgentName,
    setReasoningLevel,
    showSavedFeedback,
    syncControls,
  };
}

