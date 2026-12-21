export function createAppState() {
  return {
    connected: false,
    busy: false,
    status: "connecting",
    activeTab: "chat",
    activeSessionId: "",
    sessions: [],
    tasks: [],
    agents: [],
    tools: [],
    activeAgent: "main",
    apiConfigured: true,
    didAutoOpenSettings: false,
    settings: null,
    pendingFeedback: null,
    unreadTaskAlerts: 0,
    councilPersonas: [],
    councilDefaultModel: "",
    councils: [],
    runningCouncilId: null,
    podcasts: [],
    runningPodcastId: null,
    memories: [],
    memoryScopes: ["global"],
    memoryLoading: false,
    memoryExtracting: false,
  };
}

export function isUiLocked(state) {
  return !state.connected || state.busy;
}

