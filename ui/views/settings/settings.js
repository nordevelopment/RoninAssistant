import { requireEl } from "../../core/dom.js";
import { showInlineFeedback } from "../../core/format.js";

export function createSettingsView({
  root,
  state,
  sendCommand,
  onShowGlobalError,
  onHideGlobalError,
}) {
  const settingsSetupBanner = requireEl(root, "#settings-setup-banner");
  const settingsSetupMessage = requireEl(root, "#settings-setup-message");
  const settingsForm = requireEl(root, "#settings-form");
  const settingModelInput = requireEl(root, "#setting-model-input");
  const settingReasoningSelect = requireEl(root, "#setting-reasoning-select");
  const settingTemperatureInput = requireEl(root, "#setting-temperature-input");
  const settingMaxRoundsInput = requireEl(root, "#setting-max-rounds-input");
  const settingMaxHistoryInput = requireEl(root, "#setting-max-history-input");
  const saveSettingsBtn = requireEl(root, "#save-settings-btn");
  const settingsFeedback = requireEl(root, "#settings-feedback");
  const envWorkspace = requireEl(root, "#env-workspace");
  const envApiUrl = requireEl(root, "#env-api-url");
  const envApiKey = requireEl(root, "#env-api-key");
  const envApiKeyStatus = requireEl(root, "#env-api-key-status");
  const toggleApiKeyBtn = requireEl(root, "#toggle-api-key-btn");

  const toolsCountBadge = requireEl(root, "#tools-count-badge");
  const toolsEmpty = requireEl(root, "#tools-empty");
  const toolsList = requireEl(root, "#tools-list");

  function setApiKeyVisibility(visible) {
    envApiKey.type = visible ? "text" : "password";
    toggleApiKeyBtn.textContent = visible ? "Hide" : "Show";
    toggleApiKeyBtn.setAttribute("aria-label", visible ? "Hide API key" : "Show API key");
    toggleApiKeyBtn.setAttribute("aria-pressed", visible ? "true" : "false");
  }

  toggleApiKeyBtn.addEventListener("click", () => {
    setApiKeyVisibility(envApiKey.type === "password");
  });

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
    envWorkspace.textContent = s.workspace || "—";
    envApiUrl.value = s.api_url || "";

    const keyConfigured = Boolean(s.api_key_configured);
    envApiKeyStatus.classList.toggle("is-configured", keyConfigured);
    envApiKeyStatus.classList.toggle("is-missing", !keyConfigured);
    envApiKeyStatus.textContent = keyConfigured
      ? `Configured (${s.api_key_masked || "set"})`
      : "Not set";
    envApiKey.placeholder = keyConfigured
      ? "Leave empty to keep current key"
      : "Enter your API key";

    const apiConfigured = s.api_configured !== false;
    settingsSetupBanner.hidden = apiConfigured;
    if (!apiConfigured) {
      const missingList = Array.isArray(s.missing_config) && s.missing_config.length > 0
        ? s.missing_config.join(", ")
        : "AI_API_KEY";
      settingsSetupMessage.textContent = `Missing ${missingList}. Fill in the fields below and click Save settings (saved to .env).`;
    }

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

  function setActiveAgentName(_name) {
    // Active agent display was removed from the Settings Environment card.
  }

  function setReasoningLevel(level) {
    settingReasoningSelect.value = level;
  }

  function showSavedFeedback() {
    envApiKey.value = "";
    setApiKeyVisibility(false);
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
    const apiUrl = envApiUrl.value.trim();
    const apiKey = envApiKey.value.trim();
    if (!model) {
      onShowGlobalError("Please enter a model.");
      return;
    }
    if (!apiUrl) {
      onShowGlobalError("Please enter an API endpoint URL.");
      return;
    }
    try {
      const parsedUrl = new URL(apiUrl);
      if (parsedUrl.protocol !== "http:" && parsedUrl.protocol !== "https:") {
        throw new Error("Unsupported protocol");
      }
    } catch {
      onShowGlobalError("Please enter a valid http:// or https:// API endpoint URL.");
      return;
    }
    if (!state.settings?.api_key_configured && !apiKey) {
      onShowGlobalError("Please enter an API key.");
      envApiKey.focus();
      return;
    }
    onHideGlobalError();
    state.pendingFeedback = "settings";
    const payload = {
      type: "update_settings",
      model,
      reasoning_level: reasoningLevel,
      temperature,
      max_tool_rounds: maxToolRounds,
      max_history_turns: maxHistoryTurns,
      api_url: apiUrl,
    };
    if (apiKey) {
      payload.api_key = apiKey;
    }
    sendCommand(payload);
  });

  return {
    render,
    setActiveAgentName,
    setReasoningLevel,
    showSavedFeedback,
    syncControls,
  };
}

