import { requireEl } from "../core/dom.js";

export function createSidebar({
  state,
  sendCommand,
  onSwitchTab,
  onHideGlobalError,
  onSyncControls,
}) {
  const sidebar = requireEl(document, "#chats-sidebar");
  const backdrop = requireEl(document, "#sidebar-backdrop");
  const toggleBtn = requireEl(document, "#chats-toggle-btn");
  const newChatBtn = requireEl(document, "#new-chat-btn");
  const sessionsList = requireEl(document, "#sessions-list");
  const tasksBadge = requireEl(document, "#tasks-badge");
  const navButtons = Array.from(sidebar.querySelectorAll("[data-nav-tab]"));

  function setDrawerOpen(open) {
    sidebar.classList.toggle("is-open", open);
    backdrop.hidden = !open;
    toggleBtn.setAttribute("aria-expanded", String(open));
  }

  function setActiveTab(tab) {
    for (const btn of navButtons) {
      btn.classList.toggle("is-active", btn.dataset.navTab === tab);
    }
    if (tab === "tasks") {
      clearTasksBadge();
    }
  }

  function incrementTasksBadge() {
    state.unreadTaskAlerts += 1;
    tasksBadge.textContent = String(state.unreadTaskAlerts);
    tasksBadge.hidden = false;
  }

  function clearTasksBadge() {
    state.unreadTaskAlerts = 0;
    tasksBadge.hidden = true;
    tasksBadge.textContent = "0";
  }

  function renderSessions() {
    sessionsList.innerHTML = "";
    for (const session of state.sessions) {
      const li = document.createElement("li");
      li.className = `session-item${session.id === state.activeSessionId ? " is-active" : ""}`;

      const selectBtn = document.createElement("button");
      selectBtn.className = "session-select-btn";
      selectBtn.type = "button";
      selectBtn.dataset.sessionId = session.id;

      const titleSpan = document.createElement("span");
      titleSpan.className = "session-title";
      titleSpan.textContent = session.title || "New chat";
      selectBtn.append(titleSpan);

      const deleteBtn = document.createElement("button");
      deleteBtn.className = "session-delete-btn";
      deleteBtn.type = "button";
      deleteBtn.dataset.deleteSessionId = session.id;
      deleteBtn.setAttribute("aria-label", `Delete chat ${session.title}`);
      deleteBtn.textContent = "×";

      li.append(selectBtn, deleteBtn);
      sessionsList.appendChild(li);
    }
    onSyncControls();
  }

  function syncControls(locked) {
    newChatBtn.disabled = locked;
    for (const btn of sessionsList.querySelectorAll(".session-delete-btn, .session-select-btn")) {
      btn.disabled = locked;
    }
  }

  toggleBtn.addEventListener("click", () => {
    setDrawerOpen(!sidebar.classList.contains("is-open"));
  });

  backdrop.addEventListener("click", () => setDrawerOpen(false));

  for (const btn of navButtons) {
    btn.addEventListener("click", () => {
      onSwitchTab(btn.dataset.navTab || "chat");
      setDrawerOpen(false);
    });
  }

  newChatBtn.addEventListener("click", () => {
    onHideGlobalError();
    onSwitchTab("chat");
    setDrawerOpen(false);
    sendCommand({ type: "new_chat" });
  });

  sessionsList.addEventListener("click", (event) => {
    const delBtn = event.target.closest("[data-delete-session-id]");
    if (delBtn) {
      sendCommand({ type: "delete_chat", session_id: delBtn.dataset.deleteSessionId });
      return;
    }
    const selBtn = event.target.closest("[data-session-id]");
    if (selBtn) {
      onSwitchTab("chat");
      setDrawerOpen(false);
      sendCommand({ type: "switch_chat", session_id: selBtn.dataset.sessionId });
    }
  });

  return {
    setDrawerOpen,
    setActiveTab,
    incrementTasksBadge,
    clearTasksBadge,
    renderSessions,
    syncControls,
  };
}

