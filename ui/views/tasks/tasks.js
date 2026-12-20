import { requireEl } from "../../core/dom.js";
import { formatLogTime, formatTimestamp } from "../../core/format.js";
import { renderMarkdown } from "../../core/markdown.js";

function formatScheduleLabel(task) {
  if (task.schedule_type === "manual") {
    return "Manual";
  }
  if (task.schedule_type === "interval") {
    return `Every ${task.interval_minutes} min`;
  }
  if (task.schedule_type === "daily") {
    return `Daily at ${task.daily_time}`;
  }
  if (task.schedule_type === "once") {
    return `Once (${formatTimestamp(task.run_at)})`;
  }
  return task.schedule_type;
}

function formatTaskStatus(status) {
  const labels = {
    idle: "Idle",
    running: "Running...",
    completed: "Completed",
    failed: "Failed",
    cancelled: "Stopped",
  };
  return labels[status] || status;
}

function stepIcon(status) {
  if (status === "done") return "✓";
  if (status === "running") return "⏳";
  if (status === "failed") return "✕";
  if (status === "cancelled") return "■";
  return "○";
}

function buildLogRow(entry) {
  const li = document.createElement("li");
  li.className = `task-log-row task-log-${entry.level || "info"}`;
  const timeEl = document.createElement("span");
  timeEl.className = "task-log-time";
  timeEl.textContent = formatLogTime(entry.created_at);
  const msgEl = document.createElement("span");
  msgEl.textContent = entry.message || "";
  li.append(timeEl, msgEl);
  return li;
}

export function createTasksView({ root, state, sendCommand, onShowGlobalError }) {
  const taskForm = requireEl(root, "#task-form");
  const taskTitleInput = requireEl(root, "#task-title-input");
  const taskGoalInput = requireEl(root, "#task-goal-input");
  const taskScheduleSelect = requireEl(root, "#task-schedule-select");
  const taskIntervalGroup = requireEl(root, "#task-interval-group");
  const taskIntervalInput = requireEl(root, "#task-interval-input");
  const taskDailyGroup = requireEl(root, "#task-daily-group");
  const taskDailyInput = requireEl(root, "#task-daily-input");
  const taskOnceGroup = requireEl(root, "#task-once-group");
  const taskOnceInput = requireEl(root, "#task-once-input");
  const taskAutoApprove = requireEl(root, "#task-auto-approve");
  const createRunTaskBtn = requireEl(root, "#create-run-task-btn");
  const tasksEmpty = requireEl(root, "#tasks-empty");
  const tasksList = requireEl(root, "#tasks-list");

  const openLogTaskIds = new Set();

  function updateScheduleFields() {
    const stype = taskScheduleSelect.value;
    taskIntervalGroup.hidden = stype !== "interval";
    taskDailyGroup.hidden = stype !== "daily";
    taskOnceGroup.hidden = stype !== "once";
  }

  function render() {
    tasksList.innerHTML = "";
    tasksEmpty.hidden = state.tasks.length > 0;

    for (const task of state.tasks) {
      const latestRun = task.latest_run;
      const status = latestRun ? latestRun.status : task.last_status || "idle";
      const isRunning = status === "running";
      if (isRunning) {
        openLogTaskIds.add(task.id);
      }

      const card = document.createElement("article");
      card.className = "task-card";
      card.dataset.taskId = task.id;

      const header = document.createElement("div");
      header.className = "task-card-header";

      const titleWrap = document.createElement("div");
      titleWrap.className = "task-card-title-wrap";
      const titleEl = document.createElement("h3");
      titleEl.className = "task-card-title";
      titleEl.textContent = task.title;
      const goalEl = document.createElement("p");
      goalEl.className = "task-card-goal";
      goalEl.textContent = task.goal;

      const metaRow = document.createElement("div");
      metaRow.className = "task-meta-row";
      const statusBadge = document.createElement("span");
      statusBadge.className = `task-status-badge task-status-${status}`;
      statusBadge.textContent = formatTaskStatus(status);
      const schedSpan = document.createElement("span");
      schedSpan.textContent = formatScheduleLabel(task);
      metaRow.append(statusBadge, schedSpan);

      if (task.next_run_at && task.enabled) {
        const nextSpan = document.createElement("span");
        nextSpan.textContent = `Next run: ${formatTimestamp(task.next_run_at)}`;
        metaRow.append(nextSpan);
      }
      if (task.auto_approve) {
        const autoSpan = document.createElement("span");
        autoSpan.textContent = "Auto-approve on";
        metaRow.append(autoSpan);
      }
      titleWrap.append(titleEl, goalEl, metaRow);

      const actions = document.createElement("div");
      actions.className = "task-card-actions";

      if (isRunning) {
        const stopTaskBtn = document.createElement("button");
        stopTaskBtn.className = "btn btn-danger btn-sm";
        stopTaskBtn.type = "button";
        stopTaskBtn.dataset.taskAction = "cancel";
        stopTaskBtn.dataset.taskId = task.id;
        stopTaskBtn.textContent = "Stop";
        actions.appendChild(stopTaskBtn);
      } else {
        const runTaskBtn = document.createElement("button");
        runTaskBtn.className = "btn btn-primary btn-sm";
        runTaskBtn.type = "button";
        runTaskBtn.dataset.taskAction = "run";
        runTaskBtn.dataset.taskId = task.id;
        runTaskBtn.textContent = "Run";
        actions.appendChild(runTaskBtn);
      }

      if (task.schedule_type !== "manual") {
        const toggleBtn = document.createElement("button");
        toggleBtn.className = "btn btn-ghost btn-sm";
        toggleBtn.type = "button";
        toggleBtn.dataset.taskAction = "toggle";
        toggleBtn.dataset.taskId = task.id;
        toggleBtn.dataset.enabled = String(!task.enabled);
        toggleBtn.textContent = task.enabled ? "Auto: On" : "Auto: Off";
        actions.appendChild(toggleBtn);
      }

      const deleteBtn = document.createElement("button");
      deleteBtn.className = "btn btn-ghost btn-sm";
      deleteBtn.type = "button";
      deleteBtn.dataset.taskAction = "delete";
      deleteBtn.dataset.taskId = task.id;
      deleteBtn.textContent = "Delete";
      actions.appendChild(deleteBtn);

      header.append(titleWrap, actions);
      card.appendChild(header);

      const plan = latestRun && Array.isArray(latestRun.plan) ? latestRun.plan : [];
      if (plan.length > 0) {
        const planList = document.createElement("ul");
        planList.className = "task-plan-list";
        for (const step of plan) {
          const item = document.createElement("li");
          item.className = `task-plan-item task-plan-${step.status || "pending"}`;
          const icon = document.createElement("span");
          icon.className = "task-plan-icon";
          icon.textContent = stepIcon(step.status);
          const text = document.createElement("span");
          text.className = "task-plan-text";
          text.textContent = step.title;
          item.append(icon, text);
          planList.appendChild(item);
        }
        card.appendChild(planList);
      }

      if (latestRun && latestRun.summary) {
        const summaryBox = document.createElement("div");
        summaryBox.className = "task-summary-box markdown-body";
        summaryBox.innerHTML = renderMarkdown(latestRun.summary);
        card.appendChild(summaryBox);
      }

      const logs = Array.isArray(task.logs) ? task.logs : [];
      if (logs.length > 0 || isRunning) {
        const details = document.createElement("details");
        details.className = "task-logs-block";
        details.open = openLogTaskIds.has(task.id);
        details.addEventListener("toggle", () => {
          if (details.open) {
            openLogTaskIds.add(task.id);
          } else {
            openLogTaskIds.delete(task.id);
          }
        });

        const summary = document.createElement("summary");
        summary.className = "steps-summary";
        summary.textContent = `Logs (${logs.length})`;
        const logList = document.createElement("ul");
        logList.className = "task-logs-list";
        logList.dataset.taskLogList = task.id;
        for (const entry of logs) {
          logList.appendChild(buildLogRow(entry));
        }
        details.append(summary, logList);
        card.appendChild(details);
        if (details.open) {
          logList.scrollTop = logList.scrollHeight;
        }
      }

      tasksList.appendChild(card);
    }
  }

  function appendLiveLog(entry) {
    const task = state.tasks.find((t) => t.id === entry.task_id);
    if (task) {
      if (!Array.isArray(task.logs)) {
        task.logs = [];
      }
      task.logs.push(entry);
    }
    const listEl = tasksList.querySelector(`[data-task-log-list="${entry.task_id}"]`);
    if (listEl) {
      listEl.appendChild(buildLogRow(entry));
      listEl.scrollTop = listEl.scrollHeight;
      const summaryEl = listEl.parentElement?.querySelector("summary");
      if (summaryEl && task) {
        summaryEl.textContent = `Logs (${task.logs.length})`;
      }
    }
  }

  function submitNewTask(runNow) {
    const goal = taskGoalInput.value.trim();
    if (!goal) {
      taskGoalInput.focus();
      return;
    }
    const title = taskTitleInput.value.trim();
    const scheduleType = taskScheduleSelect.value;
    const payload = {
      type: "create_task",
      title,
      goal,
      schedule_type: scheduleType,
      auto_approve: taskAutoApprove.checked,
      run_now: runNow,
    };
    if (scheduleType === "interval") {
      payload.interval_minutes = Number(taskIntervalInput.value || 30);
    } else if (scheduleType === "daily") {
      payload.daily_time = taskDailyInput.value || "09:00";
    } else if (scheduleType === "once") {
      if (!taskOnceInput.value) {
        onShowGlobalError("Select a date and time for the one-time run.");
        return;
      }
      payload.run_at = taskOnceInput.value;
    }

    if (sendCommand(payload)) {
      taskTitleInput.value = "";
      taskGoalInput.value = "";
      taskAutoApprove.checked = false;
    }
  }

  taskScheduleSelect.addEventListener("change", updateScheduleFields);

  taskForm.addEventListener("submit", (event) => {
    event.preventDefault();
    submitNewTask(false);
  });

  createRunTaskBtn.addEventListener("click", () => submitNewTask(true));

  tasksList.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-task-action]");
    if (!btn) {
      return;
    }
    const action = btn.dataset.taskAction;
    const taskId = btn.dataset.taskId;
    if (action === "run") {
      openLogTaskIds.add(taskId);
      sendCommand({ type: "run_task", task_id: taskId });
    } else if (action === "cancel") {
      sendCommand({ type: "cancel_task", task_id: taskId });
    } else if (action === "toggle") {
      sendCommand({
        type: "toggle_task",
        task_id: taskId,
        enabled: btn.dataset.enabled === "true",
      });
    } else if (action === "delete") {
      sendCommand({ type: "delete_task", task_id: taskId });
    }
  });

  updateScheduleFields();

  return {
    render,
    appendLiveLog,
  };
}

