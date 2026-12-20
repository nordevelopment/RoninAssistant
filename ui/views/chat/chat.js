import { copyWithButtonFeedback } from "../../core/clipboard.js";
import { requireEl } from "../../core/dom.js";
import { formatDuration } from "../../core/format.js";
import {
  MAX_CHAT_IMAGES,
  formatFileSize,
  resizeImageForSend,
  validateImageFile,
} from "../../core/image.js";
import { renderMarkdown } from "../../core/markdown.js";

export function createChatView({
  root,
  state,
  sendCommand,
  onSetStatus,
  onShowGlobalError,
  onHideGlobalError,
  onSyncControls,
}) {
  const messagesEl = requireEl(root, "#messages");
  const emptyStateEl = requireEl(root, "#empty-state");
  const composerForm = requireEl(root, "#composer-form");
  const attachmentsEl = requireEl(root, "#composer-attachments");
  const imageInput = requireEl(root, "#image-input");
  const attachImageBtn = requireEl(root, "#attach-image-btn");
  const extractMemoryBtn = requireEl(root, "#extract-memory-btn");
  const promptInput = requireEl(root, "#prompt-input");
  const stopBtn = requireEl(root, "#stop-btn");
  const sendBtn = requireEl(root, "#send-btn");
  const lightboxEl = requireEl(root, "#image-lightbox");
  const lightboxImg = requireEl(root, "#image-lightbox-img");
  const lightboxCloseBtn = requireEl(root, "#image-lightbox-close");

  let activeTurn = null;
  let renderScheduled = false;
  let preparingImages = false;
  let dragDepth = 0;
  let nextAttachmentId = 1;
  const pendingImages = [];
  const confirmCards = new Map();

  function isNearBottom() {
    return messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 90;
  }

  function scrollToBottom(force = false) {
    if (force || isNearBottom()) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  function ensureEmptyStateVisibility() {
    const hasMessages = messagesEl.querySelector(".message") !== null;
    emptyStateEl.hidden = hasMessages;
  }

  function openLightbox(src) {
    if (!src) {
      return;
    }
    lightboxImg.src = src;
    lightboxEl.hidden = false;
  }

  function closeLightbox() {
    lightboxEl.hidden = true;
    lightboxImg.removeAttribute("src");
  }

  function renderAttachments() {
    attachmentsEl.innerHTML = "";
    attachmentsEl.hidden = pendingImages.length === 0;

    for (const item of pendingImages) {
      const chip = document.createElement("div");
      chip.className = "attachment-chip";

      const thumbBtn = document.createElement("button");
      thumbBtn.className = "attachment-thumb-btn";
      thumbBtn.type = "button";
      thumbBtn.ariaLabel = `Open ${item.file.name || "image"}`;
      thumbBtn.addEventListener("click", () => openLightbox(item.previewUrl));

      const img = document.createElement("img");
      img.className = "attachment-thumb";
      img.src = item.previewUrl;
      img.alt = item.file.name || "Attached image";
      thumbBtn.appendChild(img);

      const meta = document.createElement("div");
      meta.className = "attachment-meta";
      const nameEl = document.createElement("span");
      nameEl.className = "attachment-name";
      nameEl.textContent = item.file.name || "Image";
      const sizeEl = document.createElement("span");
      sizeEl.className = "attachment-size";
      sizeEl.textContent = `${formatFileSize(item.file.size)} · ≤1024px`;
      meta.append(nameEl, sizeEl);

      const removeBtn = document.createElement("button");
      removeBtn.className = "btn-icon attachment-remove-btn";
      removeBtn.type = "button";
      removeBtn.textContent = "×";
      removeBtn.ariaLabel = `Remove ${item.file.name || "image"}`;
      removeBtn.addEventListener("click", () => removePendingImage(item.id));

      chip.append(thumbBtn, meta, removeBtn);
      attachmentsEl.appendChild(chip);
    }
  }

  function removePendingImage(id) {
    const idx = pendingImages.findIndex((item) => item.id === id);
    if (idx === -1) {
      return;
    }
    const [removed] = pendingImages.splice(idx, 1);
    URL.revokeObjectURL(removed.previewUrl);
    renderAttachments();
  }

  function clearPendingImages() {
    while (pendingImages.length > 0) {
      const item = pendingImages.pop();
      URL.revokeObjectURL(item.previewUrl);
    }
    renderAttachments();
  }

  function addImageFiles(fileList) {
    if (!fileList || fileList.length === 0) {
      return;
    }
    const errors = [];
    for (const file of Array.from(fileList)) {
      if (pendingImages.length >= MAX_CHAT_IMAGES) {
        errors.push(`You can attach up to ${MAX_CHAT_IMAGES} images at a time.`);
        break;
      }
      const check = validateImageFile(file);
      if (!check.ok) {
        errors.push(check.error);
        continue;
      }
      pendingImages.push({
        id: nextAttachmentId++,
        file,
        previewUrl: URL.createObjectURL(file),
      });
    }
    if (errors.length > 0 && onShowGlobalError) {
      onShowGlobalError(errors[0]);
    } else if (pendingImages.length > 0) {
      onHideGlobalError();
    }
    renderAttachments();
  }

  function appendUserMessage(text, images = []) {
    const bubble = document.createElement("article");
    bubble.className = "message message-user";

    const safeImages = Array.isArray(images) ? images.filter((u) => typeof u === "string" && u.startsWith("data:image/")) : [];
    if (safeImages.length > 0) {
      const gallery = document.createElement("div");
      gallery.className = "message-user-images";
      for (const src of safeImages) {
        const btn = document.createElement("button");
        btn.className = "message-image-btn";
        btn.type = "button";
        btn.ariaLabel = "Open image full size";
        btn.addEventListener("click", () => openLightbox(src));

        const img = document.createElement("img");
        img.className = "message-image-thumb";
        img.src = src;
        img.alt = "Attached image";
        img.loading = "lazy";
        btn.appendChild(img);
        gallery.appendChild(btn);
      }
      bubble.appendChild(gallery);
    }

    if (text) {
      const textEl = document.createElement("div");
      textEl.className = "message-user-text";
      textEl.textContent = text;
      bubble.appendChild(textEl);
    }

    messagesEl.appendChild(bubble);
    ensureEmptyStateVisibility();
    scrollToBottom(true);
  }

  function createAssistantTurn(initialPlaceholder = true) {
    const article = document.createElement("article");
    article.className = "message message-assistant";

    const header = document.createElement("div");
    header.className = "assistant-header";
    const roleLabel = document.createElement("span");
    roleLabel.className = "assistant-role";
    roleLabel.textContent = "RoninAgent";
    const copyMsgBtn = document.createElement("button");
    copyMsgBtn.className = "copy-msg-btn";
    copyMsgBtn.type = "button";
    copyMsgBtn.textContent = "Copy";
    copyMsgBtn.hidden = true;
    header.append(roleLabel, copyMsgBtn);

    const stepsBlock = document.createElement("details");
    stepsBlock.className = "steps-block";
    stepsBlock.hidden = true;
    const stepsSummary = document.createElement("summary");
    stepsSummary.className = "steps-summary";
    const stepsList = document.createElement("ul");
    stepsList.className = "steps-list";
    stepsBlock.append(stepsSummary, stepsList);

    const body = document.createElement("div");
    body.className = "markdown-body";
    if (initialPlaceholder) {
      body.innerHTML = `<span class="thinking-placeholder">Thinking...</span>`;
    }

    const notesContainer = document.createElement("div");
    const statsBar = document.createElement("div");
    statsBar.className = "turn-stats";
    statsBar.hidden = true;

    article.append(header, stepsBlock, body, notesContainer, statsBar);
    messagesEl.appendChild(article);
    ensureEmptyStateVisibility();
    scrollToBottom(true);

    const turn = {
      article,
      copyMsgBtn,
      stepsBlock,
      stepsSummary,
      stepsList,
      body,
      notesContainer,
      statsBar,
      rawText: "",
      steps: [],
    };

    copyMsgBtn.addEventListener("click", () => {
      const textToCopy = turn.rawText || turn.body.innerText || "";
      if (textToCopy) {
        void copyWithButtonFeedback(copyMsgBtn, textToCopy);
      }
    });

    return turn;
  }

  function getOrCreateActiveTurn() {
    if (!activeTurn) {
      activeTurn = createAssistantTurn(true);
    }
    return activeTurn;
  }

  function updateStepsSummary(turn) {
    if (turn.steps.length === 0) {
      turn.stepsBlock.hidden = true;
      return;
    }
    turn.stepsBlock.hidden = false;
    const pending = turn.steps.find((s) => s.pending);
    if (pending) {
      turn.stepsSummary.textContent = `Running: ${pending.name}... (${turn.steps.length})`;
      return;
    }
    const hasElapsed = turn.steps.some((s) => s.elapsed > 0);
    const totalElapsed = turn.steps.reduce((acc, s) => acc + (s.elapsed || 0), 0);
    turn.stepsSummary.textContent = hasElapsed
      ? `Steps (${turn.steps.length}) · done in ${formatDuration(totalElapsed)}`
      : `Steps (${turn.steps.length})`;
  }

  function addStepToTurn(turn, name, detailsText, summaryText = null, elapsed = null) {
    const item = document.createElement("li");
    const isPending = summaryText === null;
    const isError = typeof summaryText === "string" && summaryText.startsWith("Tool error:");
    item.className = `step-item ${isPending ? "step-pending" : isError ? "step-error" : "step-done"}`;

    const badge = document.createElement("span");
    badge.className = "step-badge";
    badge.textContent = isPending ? `calling ${name}` : name;

    const details = document.createElement("span");
    details.className = "step-details";
    details.textContent = detailsText ? `(${detailsText})` : "";

    const resultEl = document.createElement("span");
    resultEl.className = "step-result";
    if (!isPending) {
      resultEl.textContent = `→ ${summaryText || "done"}`;
    }

    const timeEl = document.createElement("span");
    timeEl.className = "step-time";
    if (typeof elapsed === "number") {
      timeEl.textContent = formatDuration(elapsed);
    }

    item.append(badge, details, resultEl, timeEl);
    turn.stepsList.appendChild(item);

    const stepRecord = {
      name,
      pending: isPending,
      elapsed: typeof elapsed === "number" ? elapsed : 0,
      item,
      badge,
      resultEl,
      timeEl,
    };
    turn.steps.push(stepRecord);
    updateStepsSummary(turn);
    return stepRecord;
  }

  function scheduleRenderActiveTurn() {
    if (renderScheduled) {
      return;
    }
    renderScheduled = true;
    requestAnimationFrame(() => {
      renderScheduled = false;
      const turn = activeTurn;
      if (!turn) {
        return;
      }
      if (turn.rawText) {
        const shouldStick = isNearBottom();
        turn.body.innerHTML = renderMarkdown(turn.rawText);
        turn.copyMsgBtn.hidden = false;
        if (shouldStick) {
          scrollToBottom(true);
        }
      }
    });
  }

  function finalizeTurnBody(turn, finalText) {
    const text = finalText ?? turn.rawText;
    turn.rawText = text;
    if (text) {
      turn.body.innerHTML = renderMarkdown(text);
      turn.copyMsgBtn.hidden = false;
    } else {
      turn.body.textContent = "";
      turn.copyMsgBtn.hidden = true;
    }
  }

  function addTurnNote(turn, kind, text) {
    const note = document.createElement("div");
    note.className = `turn-note turn-note-${kind}`;
    note.textContent = text;
    turn.notesContainer.appendChild(note);
  }

  function formatConfirmPreview(event) {
    const args = event.arguments || {};
    if (event.tool === "run_command") {
      return `Command:\n${args.command || event.details || ""}`;
    }
    if (event.tool === "replace_in_file") {
      const oldText = String(args.old_text || "");
      const newText = String(args.new_text || "");
      const clip = (s) => (s.length > 300 ? `${s.slice(0, 300)}...` : s);
      return `File: ${args.path || ""}\n\n--- Before ---\n${clip(oldText)}\n\n+++ After +++\n${clip(newText)}`;
    }
    return JSON.stringify(args, null, 2);
  }

  function renderConfirmCard(turn, event) {
    const confirmId = event.confirm_id;
    if (confirmCards.has(confirmId)) {
      return;
    }

    const card = document.createElement("div");
    card.className = "confirm-card";

    const title = document.createElement("div");
    title.className = "confirm-title";
    title.textContent = `Confirmation required: ${event.tool}`;

    const preview = document.createElement("pre");
    preview.className = "confirm-preview";
    preview.textContent = formatConfirmPreview(event);

    const actions = document.createElement("div");
    actions.className = "confirm-actions";

    const rejectBtn = document.createElement("button");
    rejectBtn.className = "btn btn-ghost btn-sm";
    rejectBtn.type = "button";
    rejectBtn.textContent = "Reject";

    const allowBtn = document.createElement("button");
    allowBtn.className = "btn btn-success btn-sm";
    allowBtn.type = "button";
    allowBtn.textContent = "Allow";

    function respond(allowed) {
      allowBtn.disabled = true;
      rejectBtn.disabled = true;
      sendCommand({ type: "confirm_response", confirm_id: confirmId, allowed });
    }

    allowBtn.addEventListener("click", () => respond(true));
    rejectBtn.addEventListener("click", () => respond(false));

    actions.append(rejectBtn, allowBtn);
    card.append(title, preview, actions);
    turn.notesContainer.appendChild(card);

    confirmCards.set(confirmId, { card, title, allowBtn, rejectBtn, actions });
    scrollToBottom(true);
  }

  function resolveConfirmCard(confirmId, allowed) {
    const entry = confirmCards.get(confirmId);
    if (!entry) {
      return;
    }
    entry.allowBtn.disabled = true;
    entry.rejectBtn.disabled = true;
    entry.actions.hidden = true;
    entry.card.classList.add(allowed ? "is-allowed" : "is-rejected");
    entry.title.textContent = allowed ? "Allowed by user" : "Rejected by user";
  }

  function renderTurnStats(turn, stats) {
    const parts = [];
    if (typeof stats.elapsed === "number") {
      parts.push(`⏱ ${formatDuration(stats.elapsed)}`);
    }
    if (typeof stats.total_tokens === "number" && stats.total_tokens > 0) {
      parts.push(
        `🪙 ${stats.total_tokens.toLocaleString()} tokens (${(stats.prompt_tokens || 0).toLocaleString()} in / ${(stats.completion_tokens || 0).toLocaleString()} out)`
      );
    }
    if (typeof stats.cost === "number") {
      parts.push(`💰 $${stats.cost.toFixed(6)}`);
    }
    if (parts.length === 0) {
      return;
    }
    turn.statsBar.hidden = false;
    turn.statsBar.textContent = parts.join("   •   ");
  }

  function clear() {
    activeTurn = null;
    confirmCards.clear();
    for (const node of Array.from(messagesEl.querySelectorAll(".message"))) {
      node.remove();
    }
    ensureEmptyStateVisibility();
  }

  function renderHistory(items) {
    clear();
    for (const item of items) {
      if (item.role === "user") {
        appendUserMessage(item.text || "", item.images || []);
      } else if (item.role === "assistant") {
        const turn = createAssistantTurn(false);
        for (const step of item.steps || []) {
          addStepToTurn(turn, step.name, step.details, step.summary || "done", null);
        }
        finalizeTurnBody(turn, item.text || "");
      }
    }
    scrollToBottom(true);
  }

  function resizeTextarea() {
    promptInput.style.height = "auto";
    promptInput.style.height = `${Math.min(promptInput.scrollHeight, 180)}px`;
  }

  function submitPrompt(rawText, images = []) {
    const text = rawText.trim();
    const hasImages = Array.isArray(images) && images.length > 0;
    if ((!text && !hasImages) || state.busy || !state.connected) {
      return;
    }
    onHideGlobalError();
    appendUserMessage(text, images);
    activeTurn = createAssistantTurn(true);
    state.busy = true;
    onSetStatus("thinking", "Thinking...");
    onSyncControls();
    const payload = hasImages ? { type: "chat", text, images } : { type: "chat", text };
    sendCommand(payload);
  }

  function syncControls({ locked, busy, connected }) {
    const disabled = locked || preparingImages;
    const hasMessages = messagesEl.querySelector(".message") !== null;
    sendBtn.disabled = disabled;
    attachImageBtn.disabled = disabled;
    extractMemoryBtn.disabled = disabled || !hasMessages || Boolean(state.memoryExtracting);
    stopBtn.hidden = !busy;
    stopBtn.disabled = !connected;
  }

  composerForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (preparingImages || state.busy || !state.connected) {
      return;
    }
    const text = promptInput.value;
    const hasImages = pendingImages.length > 0;
    if (!text.trim() && !hasImages) {
      return;
    }

    if (!hasImages) {
      promptInput.value = "";
      resizeTextarea();
      submitPrompt(text);
      return;
    }

    preparingImages = true;
    sendBtn.textContent = "Processing...";
    onSyncControls();
    onHideGlobalError();

    const filesSnapshot = pendingImages.map((item) => item.file);
    try {
      const resizedUrls = [];
      for (const file of filesSnapshot) {
        const result = await resizeImageForSend(file);
        resizedUrls.push(result.dataUrl);
      }
      if (state.busy || !state.connected) {
        preparingImages = false;
        sendBtn.textContent = "Send";
        onSyncControls();
        if (onShowGlobalError) {
          onShowGlobalError("No connection to the server. Please try sending again.");
        }
        return;
      }
      promptInput.value = "";
      resizeTextarea();
      clearPendingImages();
      preparingImages = false;
      sendBtn.textContent = "Send";
      submitPrompt(text, resizedUrls);
    } catch (err) {
      preparingImages = false;
      sendBtn.textContent = "Send";
      onSyncControls();
      if (onShowGlobalError) {
        onShowGlobalError(err instanceof Error ? err.message : "Failed to process image.");
      }
    }
  });

  attachImageBtn.addEventListener("click", () => {
    if (!attachImageBtn.disabled) {
      imageInput.click();
    }
  });

  extractMemoryBtn.addEventListener("click", () => {
    if (extractMemoryBtn.disabled) {
      return;
    }
    onHideGlobalError();
    state.memoryExtracting = true;
    onSyncControls();
    sendCommand({ type: "extract_memories_from_chat" });
  });

  imageInput.addEventListener("change", () => {
    addImageFiles(imageInput.files);
    imageInput.value = "";
  });

  promptInput.addEventListener("paste", (event) => {
    const items = event.clipboardData?.items;
    if (!items || items.length === 0) {
      return;
    }
    const imageFiles = [];
    for (const item of Array.from(items)) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          imageFiles.push(file);
        }
      }
    }
    if (imageFiles.length > 0) {
      event.preventDefault();
      addImageFiles(imageFiles);
    }
  });

  root.addEventListener("dragenter", (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) {
      return;
    }
    event.preventDefault();
    dragDepth += 1;
    composerForm.classList.add("is-dragover");
  });

  root.addEventListener("dragover", (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) {
      return;
    }
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  });

  root.addEventListener("dragleave", (event) => {
    if (!event.dataTransfer?.types?.includes("Files")) {
      return;
    }
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      composerForm.classList.remove("is-dragover");
    }
  });

  root.addEventListener("drop", (event) => {
    if (!event.dataTransfer?.files?.length) {
      return;
    }
    event.preventDefault();
    dragDepth = 0;
    composerForm.classList.remove("is-dragover");
    if (!attachImageBtn.disabled) {
      addImageFiles(event.dataTransfer.files);
    }
  });

  lightboxCloseBtn.addEventListener("click", closeLightbox);
  lightboxEl.addEventListener("click", (event) => {
    if (event.target === lightboxEl) {
      closeLightbox();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !lightboxEl.hidden) {
      closeLightbox();
    }
  });

  promptInput.addEventListener("input", resizeTextarea);

  promptInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      composerForm.requestSubmit();
    } else if (event.key === "Escape" && state.busy) {
      sendCommand({ type: "cancel" });
    }
  });

  stopBtn.addEventListener("click", () => {
    sendCommand({ type: "cancel" });
  });

  messagesEl.addEventListener("click", (event) => {
    const starter = event.target.closest(".starter-chip");
    if (starter) {
      submitPrompt(starter.dataset.prompt || "");
    }
  });

  return {
    clear,
    renderHistory,
    syncControls,
    hasActiveTurn() {
      return activeTurn !== null;
    },
    handleThinking() {
      getOrCreateActiveTurn();
    },
    handleIdle() {
      if (activeTurn && !activeTurn.rawText && activeTurn.notesContainer.childElementCount === 0) {
        activeTurn.body.textContent = "";
      }
      activeTurn = null;
    },
    handleConfirmRequest(event) {
      const turn = getOrCreateActiveTurn();
      renderConfirmCard(turn, event);
    },
    handleConfirmResolved(event) {
      resolveConfirmCard(event.confirm_id, Boolean(event.allowed));
    },
    handleToken(event) {
      const turn = getOrCreateActiveTurn();
      turn.rawText += event.text || "";
      scheduleRenderActiveTurn();
    },
    handleToolCall(event) {
      const turn = getOrCreateActiveTurn();
      addStepToTurn(turn, event.name, event.details, null, null);
      scrollToBottom();
    },
    handleToolResult(event) {
      const turn = getOrCreateActiveTurn();
      const step =
        [...turn.steps].reverse().find((s) => s.pending && s.name === event.name) ||
        [...turn.steps].reverse().find((s) => s.pending);
      if (step) {
        step.pending = false;
        step.elapsed = typeof event.elapsed === "number" ? event.elapsed : 0;
        const isError = typeof event.summary === "string" && event.summary.startsWith("Tool error:");
        step.item.className = `step-item ${isError ? "step-error" : "step-done"}`;
        step.badge.textContent = step.name;
        step.resultEl.textContent = `→ ${event.summary || "done"}`;
        step.timeEl.textContent = formatDuration(step.elapsed);
      }
      updateStepsSummary(turn);
      scrollToBottom();
    },
    handleStats(event) {
      if (activeTurn) {
        renderTurnStats(activeTurn, event);
      }
    },
    handleAnswer(event) {
      const turn = getOrCreateActiveTurn();
      finalizeTurnBody(turn, event.text || turn.rawText);
      scrollToBottom();
    },
    handleCancelled() {
      for (const confirmId of confirmCards.keys()) {
        resolveConfirmCard(confirmId, false);
      }
      if (activeTurn) {
        if (!activeTurn.rawText) {
          activeTurn.body.textContent = "";
        } else {
          finalizeTurnBody(activeTurn, activeTurn.rawText);
        }
        addTurnNote(activeTurn, "cancelled", "Request stopped by user.");
      }
    },
    handleError(message) {
      if (!activeTurn) {
        return false;
      }
      if (!activeTurn.rawText) {
        activeTurn.body.textContent = "";
      }
      addTurnNote(activeTurn, "error", message);
      scrollToBottom();
      return true;
    },
  };
}

