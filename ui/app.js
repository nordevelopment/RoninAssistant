import { createSidebar } from "./components/sidebar.js";
import { createToast } from "./components/toast.js";
import { createThemeToggle } from "./components/theme-toggle.js";
import { createTopbar } from "./components/topbar.js";
import { bindCodeCopyDelegation } from "./core/clipboard.js";
import { requireEl } from "./core/dom.js";
import { createAppState, isUiLocked } from "./core/state.js";
import { mountViewPartials } from "./core/view-loader.js";
import { createWsClient } from "./core/ws.js";
import { createAgentsView } from "./views/agents/agents.js";
import { createChatView } from "./views/chat/chat.js";
import { createCouncilView } from "./views/council/council.js";
import { createMemoryView } from "./views/memory/memory.js";
import { createPodcastsView } from "./views/podcasts/podcasts.js";
import { createSettingsView } from "./views/settings/settings.js";
import { createTasksView } from "./views/tasks/tasks.js";

async function bootstrap() {
  bindCodeCopyDelegation(document);
  const state = createAppState();

  const viewContainers = {
    chat: requireEl(document, "#chat-view"),
    council: requireEl(document, "#council-view"),
    podcasts: requireEl(document, "#podcasts-view"),
    tasks: requireEl(document, "#tasks-view"),
    agents: requireEl(document, "#agents-view"),
    memory: requireEl(document, "#memory-view"),
    settings: requireEl(document, "#settings-view"),
  };

  let wsClient = null;
  const sendCommand = (payload) => (wsClient ? wsClient.sendCommand(payload) : false);

  const topbar = createTopbar({
    state,
    sendCommand,
    onOpenAgents: () => {
      if (sidebar) {
        switchTab("agents");
      }
    },
  });
  const themeToggle = createThemeToggle();

  try {
    await mountViewPartials([
      { container: viewContainers.chat, templateUrl: "/static/views/chat/chat.html" },
      { container: viewContainers.council, templateUrl: "/static/views/council/council.html" },
      { container: viewContainers.podcasts, templateUrl: "/static/views/podcasts/podcasts.html" },
      { container: viewContainers.tasks, templateUrl: "/static/views/tasks/tasks.html" },
      { container: viewContainers.agents, templateUrl: "/static/views/agents/agents.html" },
      { container: viewContainers.memory, templateUrl: "/static/views/memory/memory.html" },
      { container: viewContainers.settings, templateUrl: "/static/views/settings/settings.html" },
    ]);
  } catch (err) {
    console.error("Failed to initialize views:", err);
    topbar.setStatus("disconnected", "UI Error");
    topbar.showGlobalError("Failed to load the interface. Please refresh the page.");
    return;
  }

  let sidebar = null;
  let chatView = null;
  let councilView = null;
  let podcastsView = null;
  let tasksView = null;
  let agentsView = null;
  let memoryView = null;
  let settingsView = null;

  function syncControls() {
    const locked = isUiLocked(state);
    topbar.syncControls(locked);
    sidebar.syncControls(locked);
    chatView.syncControls({ locked, busy: state.busy, connected: state.connected });
    councilView.syncControls();
    podcastsView.syncControls();
    agentsView.syncControls({ locked, connected: state.connected });
    memoryView.syncControls({ connected: state.connected });
    settingsView.syncControls(locked);
  }

  function switchTab(tab) {
    state.activeTab = tab;
    for (const [name, container] of Object.entries(viewContainers)) {
      container.hidden = name !== tab;
    }
    topbar.setSectionTitle(tab);
    sidebar.setActiveTab(tab);

    if (tab === "council" && state.connected) {
      if (state.councilPersonas.length === 0) {
        sendCommand({ type: "list_council_personas" });
      }
      sendCommand({ type: "list_councils" });
    } else if (tab === "podcasts") {
      podcastsView.onTabActivated();
    } else if (tab === "agents" && state.connected && state.agents.length === 0) {
      sendCommand({ type: "list_agents" });
    } else if (tab === "memory" && state.connected) {
      memoryView.requestRefresh();
    } else if (tab === "settings" && state.connected && !state.settings) {
      sendCommand({ type: "get_settings" });
    }
  }

  let toast = null;

  try {
    sidebar = createSidebar({
      state,
      sendCommand,
      onSwitchTab: switchTab,
      onHideGlobalError: topbar.hideGlobalError,
      onSyncControls: syncControls,
    });

    toast = createToast({
      onOpenTasks: () => switchTab("tasks"),
      onOpenMemory: () => switchTab("memory"),
      onOpenPodcasts: () => switchTab("podcasts"),
    });

    chatView = createChatView({
      root: viewContainers.chat,
      state,
      sendCommand,
      onSetStatus: topbar.setStatus,
      onShowGlobalError: topbar.showGlobalError,
      onHideGlobalError: topbar.hideGlobalError,
      onSyncControls: syncControls,
    });

    councilView = createCouncilView({
      root: viewContainers.council,
      state,
      sendCommand,
      onShowGlobalError: topbar.showGlobalError,
      onHideGlobalError: topbar.hideGlobalError,
    });

    podcastsView = createPodcastsView({
      root: viewContainers.podcasts,
      state,
      sendCommand,
      onShowGlobalError: topbar.showGlobalError,
    });

    tasksView = createTasksView({
      root: viewContainers.tasks,
      state,
      sendCommand,
      onShowGlobalError: topbar.showGlobalError,
    });

    agentsView = createAgentsView({
      root: viewContainers.agents,
      state,
      sendCommand,
      onShowGlobalError: topbar.showGlobalError,
      onHideGlobalError: topbar.hideGlobalError,
      onSyncControls: syncControls,
    });

    memoryView = createMemoryView({
      root: viewContainers.memory,
      state,
      sendCommand,
      onShowGlobalError: topbar.showGlobalError,
      onHideGlobalError: topbar.hideGlobalError,
    });

    settingsView = createSettingsView({
      root: viewContainers.settings,
      state,
      sendCommand,
      onShowGlobalError: topbar.showGlobalError,
      onHideGlobalError: topbar.hideGlobalError,
    });
  } catch (err) {
    console.error("Failed to bind view controllers:", err);
    topbar.setStatus("disconnected", "UI Error");
    topbar.showGlobalError("Failed to initialize the interface. Try a hard refresh (Ctrl+Shift+R).");
    return;
  }

  function handleServerEvent(event) {
    const type = event.type;

    if (type === "cleared") {
      chatView.clear();
      return;
    }

    if (type === "theme") {
      themeToggle.applyTheme(event.theme);
      return;
    }

    if (type === "sessions") {
      state.sessions = Array.isArray(event.sessions) ? event.sessions : [];
      if (event.active_session_id) {
        state.activeSessionId = event.active_session_id;
      }
      sidebar.renderSessions();
      return;
    }

    if (type === "tasks") {
      state.tasks = Array.isArray(event.tasks) ? event.tasks : [];
      tasksView.render();
      return;
    }

    if (type === "task_log") {
      tasksView.appendLiveLog(event);
      return;
    }

    if (type === "task_completed") {
      toast.showTaskToast(event);
      if (state.activeTab !== "tasks") {
        sidebar.incrementTasksBadge();
      }
      return;
    }

    if (type === "agents") {
      state.agents = Array.isArray(event.agents) ? event.agents : [];
      state.tools = Array.isArray(event.tools) ? event.tools : [];
      if (event.active_agent) {
        state.activeAgent = event.active_agent;
      }
      const activeProfile = state.agents.find(
        (a) => a.is_active || a.name === state.activeAgent
      );
      topbar.setAgent(
        (activeProfile && (activeProfile.display_name || activeProfile.name)) ||
          state.activeAgent
      );
      agentsView.render();
      if (state.pendingFeedback === "agent") {
        state.pendingFeedback = null;
        agentsView.showSavedFeedback();
      }
      return;
    }

    if (type === "settings") {
      state.settings = event.settings || null;
      settingsView.render();
      if (state.pendingFeedback === "settings") {
        state.pendingFeedback = null;
        settingsView.showSavedFeedback();
      }
      return;
    }

    if (type === "memories") {
      memoryView.handleListPayload(event);
      return;
    }

    if (type === "memories_search_result") {
      memoryView.handleSearchPayload(event);
      return;
    }

    if (type === "memory_saved") {
      memoryView.handleSaved(event);
      return;
    }

    if (type === "memory_archived") {
      memoryView.handleArchived(event);
      return;
    }

    if (type === "memory_restored") {
      memoryView.handleRestored(event);
      return;
    }

    if (type === "memories_exported") {
      memoryView.handleExported(event.markdown || "");
      return;
    }

    if (type === "memories_imported") {
      memoryView.handleImported(event);
      return;
    }

    if (type === "memories_extracted") {
      state.memoryExtracting = false;
      syncControls();
      const added = Number(event.added || 0);
      const updated = Number(event.updated || 0);
      if (added + updated > 0) {
        toast.showMemoryToast(
          "Memory updated from chat",
          `Added: ${added}, updated: ${updated}`
        );
      } else {
        toast.showMemoryToast("No new facts found", "No new long-term facts were found in the current chat.");
      }
      if (state.activeTab === "memory") {
        memoryView.requestRefresh();
      }
      return;
    }

    if (type === "memory_updated") {
      if (event.tool === "memory_save" || event.tool === "memory_update" || event.tool === "memory_forget") {
        const actionLabel =
          event.tool === "memory_forget"
            ? "Agent archived a memory entry"
            : event.tool === "memory_update"
              ? "Agent updated a memory entry"
              : "Agent saved a new fact to memory";
        toast.showMemoryToast(actionLabel, event.category ? `Category: ${event.category}` : "");
      }
      if (state.activeTab === "memory") {
        memoryView.requestRefresh();
      }
      return;
    }

    if (type === "history") {
      if (!state.busy) {
        chatView.renderHistory(Array.isArray(event.messages) ? event.messages : []);
        syncControls();
      }
      return;
    }

    if (type === "state") {
      state.busy = Boolean(event.busy);
      if (event.active_session_id) {
        state.activeSessionId = event.active_session_id;
      }
      if (event.agent_name) {
        state.activeAgent = event.agent_name;
        settingsView.setActiveAgentName(event.agent_name);
        topbar.setAgent(event.agent_display_name || event.agent_name);
      }
      if (event.model) {
        topbar.setModel(event.model);
        const modelChanged = state.councilDefaultModel !== event.model;
        state.councilDefaultModel = event.model;
        if (state.settings) {
          state.settings.model = event.model;
        }
        if (modelChanged && state.councilPersonas.length > 0) {
          councilView.renderPersonas();
        }
      }
      if (event.reasoning_level) {
        topbar.setReasoning(event.reasoning_level);
        settingsView.setReasoningLevel(event.reasoning_level);
        if (state.settings) {
          state.settings.reasoning_level = event.reasoning_level;
        }
      }
      if (typeof event.api_configured === "boolean") {
        state.apiConfigured = event.api_configured;
        if (!event.api_configured && !state.didAutoOpenSettings) {
          state.didAutoOpenSettings = true;
          switchTab("settings");
        }
      }
      if (state.connected) {
        if (event.status === "waiting_confirm") {
          topbar.setStatus("waiting_confirm", "Awaiting confirmation");
        } else {
          topbar.setStatus(state.busy ? "thinking" : "idle", state.busy ? "Thinking..." : "Ready");
        }
      }
      syncControls();
      return;
    }

    if (type === "status") {
      if (event.state === "waiting_confirm") {
        state.busy = true;
        topbar.setStatus("waiting_confirm", "Awaiting confirmation");
      } else if (event.state === "thinking") {
        state.busy = true;
        topbar.setStatus("thinking", "Thinking...");
        chatView.handleThinking();
      } else {
        state.busy = false;
        topbar.setStatus(state.connected ? "idle" : "disconnected", state.connected ? "Ready" : "Offline");
        chatView.handleIdle();
      }
      syncControls();
      return;
    }

    if (type === "confirm_request") {
      chatView.handleConfirmRequest(event);
      return;
    }

    if (type === "confirm_resolved") {
      chatView.handleConfirmResolved(event);
      return;
    }

    if (type === "token") {
      chatView.handleToken(event);
      return;
    }

    if (type === "tool_call") {
      chatView.handleToolCall(event);
      return;
    }

    if (type === "tool_result") {
      chatView.handleToolResult(event);
      return;
    }

    if (type === "stats") {
      chatView.handleStats(event);
      return;
    }

    if (type === "answer") {
      chatView.handleAnswer(event);
      return;
    }

    if (type === "council_personas") {
      state.councilPersonas = Array.isArray(event.personas) ? event.personas : [];
      if (typeof event.default_model === "string") {
        state.councilDefaultModel = event.default_model;
      }
      councilView.renderPersonas();
      return;
    }

    if (type === "council_persona_saved") {
      councilView.handlePersonaSaved(event.persona || null);
      return;
    }

    if (type === "councils") {
      state.councils = Array.isArray(event.councils) ? event.councils : [];
      state.runningCouncilId = event.running_council_id || null;
      councilView.handleCouncilsList();
      return;
    }

    if (type === "council_detail") {
      if (event.council) {
        councilView.handleCouncilDetail(event.council);
      }
      return;
    }

    if (type === "council_started") {
      if (event.council) {
        councilView.handleCouncilStarted(event.council);
      }
      return;
    }

    if (type === "council_stage") {
      councilView.handleCouncilStage(event);
      return;
    }

    if (type === "council_entry_start") {
      councilView.handleCouncilEntryStart(event);
      return;
    }

    if (type === "council_token") {
      councilView.handleCouncilToken(event);
      return;
    }

    if (type === "council_entry_done") {
      councilView.handleCouncilEntryDone(event);
      return;
    }

    if (type === "council_done") {
      if (event.council) {
        councilView.handleCouncilDone(event.council);
      }
      return;
    }

    if (type === "council_error") {
      councilView.handleCouncilError(event);
      return;
    }

    if (type === "podcasts") {
      state.podcasts = Array.isArray(event.podcasts) ? event.podcasts : [];
      state.runningPodcastId = event.running_podcast_id || null;
      podcastsView.handlePodcastsList();
      return;
    }

    if (type === "podcast_detail") {
      if (event.podcast) {
        podcastsView.handlePodcastDetail(event.podcast);
      }
      return;
    }

    if (type === "podcast_started") {
      if (event.podcast) {
        podcastsView.handlePodcastStarted(event.podcast);
      }
      return;
    }

    if (type === "podcast_stage") {
      podcastsView.handlePodcastStage(event);
      return;
    }

    if (type === "podcast_done") {
      if (event.podcast) {
        podcastsView.handlePodcastDone(event.podcast);
        if (state.activeTab !== "podcasts" && event.podcast.status === "completed") {
          toast.showPodcastToast("Podcast ready", event.podcast.title || "");
        }
      }
      return;
    }

    if (type === "podcast_error") {
      podcastsView.handlePodcastError(event);
      if (state.activeTab !== "podcasts") {
        toast.showPodcastToast("Podcast generation error", event.error || "", true);
      }
      return;
    }

    if (type === "podcast_deleted") {
      podcastsView.handlePodcastDeleted(event.podcast_id || "");
      return;
    }

    if (type === "cancelled") {
      chatView.handleCancelled();
      return;
    }

    if (type === "error") {
      const message = event.error || "Unknown error";
      if (state.pendingFeedback === "agent") {
        state.pendingFeedback = null;
        if (agentsView.handleSaveError(message)) {
          return;
        }
      }
      if (event.stage === "memory") {
        state.memoryExtracting = false;
        syncControls();
        if (state.activeTab === "memory") {
          memoryView.showError(message);
          return;
        }
      }
      if (event.stage === "podcast" && state.activeTab === "podcasts") {
        podcastsView.showError(message);
        return;
      }
      if (!chatView.handleError(message)) {
        topbar.showGlobalError(message);
      }
    }
  }

  wsClient = createWsClient({
    onConnecting() {
      topbar.setStatus("connecting", "Connecting...");
    },
    onOpen() {
      state.connected = true;
      topbar.hideGlobalError();
      topbar.setStatus("idle", "Ready");
      syncControls();
      sendCommand({ type: "list_agents" });
      sendCommand({ type: "get_settings" });
      sendCommand({ type: "list_council_personas" });
      sendCommand({ type: "list_councils" });
      sendCommand({ type: "list_podcasts" });
    },
    onClose() {
      state.connected = false;
      state.busy = false;
      state.runningCouncilId = null;
      state.runningPodcastId = null;
      state.memoryExtracting = false;
      state.pendingFeedback = null;
      topbar.setStatus("disconnected", "Disconnected");
      syncControls();
    },
    onEvent: handleServerEvent,
    onSendError: topbar.showGlobalError,
  });

  syncControls();
  wsClient.connect();
}

bootstrap();
