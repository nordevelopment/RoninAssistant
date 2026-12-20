import { requireEl } from "../core/dom.js";

export function createToast({ onOpenTasks, onOpenMemory, onOpenPodcasts }) {
  const taskToast = requireEl(document, "#task-toast");
  const toastTitle = requireEl(document, "#toast-title");
  const toastBody = requireEl(document, "#toast-body");
  const toastOpenBtn = requireEl(document, "#toast-open-btn");
  const toastCloseBtn = requireEl(document, "#toast-close-btn");

  let toastTimer = null;
  let currentAction = onOpenTasks;

  function openToast({ title, body, isError = false, duration = 9000, onOpen = onOpenTasks }) {
    currentAction = onOpen;
    taskToast.classList.toggle("is-error", isError);
    toastTitle.textContent = title;
    toastBody.textContent = body || "";
    taskToast.hidden = false;

    if (toastTimer) {
      clearTimeout(toastTimer);
    }
    toastTimer = setTimeout(() => {
      taskToast.hidden = true;
    }, duration);
  }

  function showTaskToast(event) {
    const isError = event.status === "failed";
    let title = `Task failed: ${event.title}`;
    if (event.status === "completed") {
      title = `Task completed: ${event.title}`;
    } else if (event.status === "cancelled") {
      title = `Task stopped: ${event.title}`;
    }
    openToast({
      title,
      body: event.summary || "",
      isError,
      duration: 9000,
      onOpen: onOpenTasks,
    });
  }

  function showMemoryToast(title, body = "") {
    openToast({
      title,
      body,
      isError: false,
      duration: 5000,
      onOpen: onOpenMemory || onOpenTasks,
    });
  }

  function showPodcastToast(title, body = "", isError = false) {
    openToast({
      title,
      body,
      isError,
      duration: 9000,
      onOpen: onOpenPodcasts || onOpenTasks,
    });
  }

  toastOpenBtn.addEventListener("click", () => {
    taskToast.hidden = true;
    if (currentAction) {
      currentAction();
    }
  });

  toastCloseBtn.addEventListener("click", () => {
    taskToast.hidden = true;
  });

  return {
    showTaskToast,
    showMemoryToast,
    showPodcastToast,
  };
}

