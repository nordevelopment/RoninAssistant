import { copyWithButtonFeedback } from "../../core/clipboard.js";
import { requireEl } from "../../core/dom.js";
import { formatTimestamp, showInlineFeedback } from "../../core/format.js";

export function createMemoryView({
  root,
  state,
  sendCommand,
  onHideGlobalError,
}) {
  const countBadge = requireEl(root, "#memory-count-badge");
  const addBtn = requireEl(root, "#memory-add-btn");
  const exportBtn = requireEl(root, "#memory-export-btn");
  const importBtn = requireEl(root, "#memory-import-btn");
  const searchInput = requireEl(root, "#memory-search-input");
  const scopeFilter = requireEl(root, "#memory-scope-filter");
  const categoryFilter = requireEl(root, "#memory-category-filter");
  const archivedToggle = requireEl(root, "#memory-archived-toggle");
  const feedbackEl = requireEl(root, "#memory-feedback");
  const errorBanner = requireEl(root, "#memory-error-banner");
  const errorText = requireEl(root, "#memory-error-text");
  const retryBtn = requireEl(root, "#memory-retry-btn");
  const loadingEl = requireEl(root, "#memory-loading");
  const emptyEl = requireEl(root, "#memory-empty");
  const emptyTextEl = requireEl(root, "#memory-empty-text");
  const emptyAddBtn = requireEl(root, "#memory-empty-add-btn");
  const listEl = requireEl(root, "#memory-list");

  const modalEl = requireEl(root, "#memory-modal");
  const modalTitle = requireEl(root, "#memory-modal-title");
  const modalCloseBtn = requireEl(root, "#memory-modal-close");
  const modalCancelBtn = requireEl(root, "#memory-modal-cancel");
  const modalSaveBtn = requireEl(root, "#memory-modal-save");
  const formEl = requireEl(root, "#memory-form");
  const contentInput = requireEl(root, "#memory-content-input");
  const categoryInput = requireEl(root, "#memory-category-input");
  const scopeInput = requireEl(root, "#memory-scope-input");
  const importanceInput = requireEl(root, "#memory-importance-input");
  const keyInput = requireEl(root, "#memory-key-input");
  const tagsInput = requireEl(root, "#memory-tags-input");
  const pinnedInput = requireEl(root, "#memory-pinned-input");

  const mdModalEl = requireEl(root, "#memory-md-modal");
  const mdTitleEl = requireEl(root, "#memory-md-title");
  const mdCloseBtn = requireEl(root, "#memory-md-close");
  const mdFileInput = requireEl(root, "#memory-md-file-input");
  const mdTextarea = requireEl(root, "#memory-md-textarea");
  const mdUploadBtn = requireEl(root, "#memory-md-upload-btn");
  const mdCopyBtn = requireEl(root, "#memory-md-copy-btn");
  const mdDownloadBtn = requireEl(root, "#memory-md-download-btn");
  const mdImportSubmitBtn = requireEl(root, "#memory-md-import-submit");

  let editingId = null;
  let searchTimer = null;
  let isSearchMode = false;

  function showFeedback(message) {
    showInlineFeedback(feedbackEl, message);
  }

  function showError(message) {
    state.memoryLoading = false;
    loadingEl.hidden = true;
    errorText.textContent = message || "Failed to load memory";
    errorBanner.hidden = false;
  }

  function hideError() {
    errorBanner.hidden = true;
    errorText.textContent = "";
  }

  function setLoading(loading) {
    state.memoryLoading = loading;
    loadingEl.hidden = !loading;
    if (loading) {
      emptyEl.hidden = true;
      listEl.hidden = true;
    }
  }

  function populateScopes(scopes) {
    const unique = Array.from(new Set(["global", ...(Array.isArray(scopes) ? scopes : [])]));
    state.memoryScopes = unique;

    const currentFilter = scopeFilter.value || "all";
    scopeFilter.innerHTML = "";
    const allOpt = document.createElement("option");
    allOpt.value = "all";
    allOpt.textContent = "All scopes";
    scopeFilter.appendChild(allOpt);
    for (const sc of unique) {
      const opt = document.createElement("option");
      opt.value = sc;
      opt.textContent = sc;
      scopeFilter.appendChild(opt);
    }
    scopeFilter.value = unique.includes(currentFilter) || currentFilter === "all" ? currentFilter : "all";

    const currentInput = scopeInput.value || "global";
    scopeInput.innerHTML = "";
    for (const sc of unique) {
      const opt = document.createElement("option");
      opt.value = sc;
      opt.textContent = sc;
      scopeInput.appendChild(opt);
    }
    scopeInput.value = unique.includes(currentInput) ? currentInput : "global";
  }

  function requestRefresh() {
    if (!state.connected) {
      return;
    }
    hideError();
    setLoading(true);
    const query = searchInput.value.trim();
    const scope = scopeFilter.value || "all";
    const category = categoryFilter.value || "all";

    if (query && !archivedToggle.checked) {
      isSearchMode = true;
      sendCommand({
        type: "search_memories",
        query,
        scope,
        category,
        limit: 50,
      });
    } else {
      isSearchMode = false;
      sendCommand({
        type: "list_memories",
        scope,
        category,
        status: archivedToggle.checked ? "archived" : "active",
        limit: 200,
      });
    }
  }

  function render() {
    setLoading(false);
    const items = Array.isArray(state.memories) ? state.memories : [];
    const query = searchInput.value.trim().toLowerCase();
    const filtered =
      archivedToggle.checked && query
        ? items.filter(
            (item) =>
              (item.content || "").toLowerCase().includes(query) ||
              (item.key || "").toLowerCase().includes(query) ||
              (item.tags || []).some((t) => t.toLowerCase().includes(query))
          )
        : items;

    countBadge.textContent = String(filtered.length);
    listEl.innerHTML = "";

    if (filtered.length === 0) {
      listEl.hidden = true;
      emptyEl.hidden = false;
      if (query) {
        emptyTextEl.textContent = "No entries match this query.";
        emptyAddBtn.hidden = true;
      } else if (archivedToggle.checked) {
        emptyTextEl.textContent = "Memory archive is empty.";
        emptyAddBtn.hidden = true;
      } else {
        emptyTextEl.textContent = "No memory entries yet. The agent will save facts automatically, or you can add them manually.";
        emptyAddBtn.hidden = false;
      }
      return;
    }

    emptyEl.hidden = true;
    listEl.hidden = false;

    for (const item of filtered) {
      const card = document.createElement("article");
      const isArchived = item.status === "archived";
      card.className = `memory-card${item.pinned ? " is-pinned" : ""}${isArchived ? " is-archived" : ""}`;

      const top = document.createElement("div");
      top.className = "memory-card-top";

      const badges = document.createElement("div");
      badges.className = "memory-card-badges";

      if (item.pinned) {
        const pinPill = document.createElement("span");
        pinPill.className = "memory-pill memory-pill-pin";
        pinPill.textContent = "Pinned";
        badges.appendChild(pinPill);
      }

      const scopePill = document.createElement("span");
      scopePill.className = "memory-pill";
      scopePill.textContent = item.scope;
      badges.appendChild(scopePill);

      const catPill = document.createElement("span");
      catPill.className = "memory-pill";
      catPill.textContent = item.category;
      badges.appendChild(catPill);

      const impPill = document.createElement("span");
      impPill.className = "memory-pill";
      impPill.textContent = `imp:${item.importance}`;
      badges.appendChild(impPill);

      if (item.key) {
        const keyPill = document.createElement("span");
        keyPill.className = "memory-pill memory-pill-key";
        keyPill.textContent = item.key;
        badges.appendChild(keyPill);
      }

      if (isArchived) {
        const archPill = document.createElement("span");
        archPill.className = "memory-pill memory-pill-archived";
        archPill.textContent = "archived";
        badges.appendChild(archPill);
      }

      const actions = document.createElement("div");
      actions.className = "memory-card-actions";

      if (!isArchived) {
        const pinBtn = document.createElement("button");
        pinBtn.type = "button";
        pinBtn.className = "btn btn-ghost btn-sm";
        pinBtn.dataset.action = "pin";
        pinBtn.dataset.id = item.id;
        pinBtn.textContent = item.pinned ? "Unpin" : "Pin";
        actions.appendChild(pinBtn);

        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "btn btn-ghost btn-sm";
        editBtn.dataset.action = "edit";
        editBtn.dataset.id = item.id;
        editBtn.textContent = "Edit";
        actions.appendChild(editBtn);

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-ghost btn-sm";
        delBtn.dataset.action = "archive";
        delBtn.dataset.id = item.id;
        delBtn.textContent = "Archive";
        actions.appendChild(delBtn);
      } else {
        const restoreBtn = document.createElement("button");
        restoreBtn.type = "button";
        restoreBtn.className = "btn btn-primary btn-sm";
        restoreBtn.dataset.action = "restore";
        restoreBtn.dataset.id = item.id;
        restoreBtn.textContent = "Restore";
        actions.appendChild(restoreBtn);
      }

      top.append(badges, actions);

      const contentP = document.createElement("p");
      contentP.className = "memory-card-content";
      contentP.textContent = item.content || "";

      const footer = document.createElement("div");
      footer.className = "memory-card-footer";

      const tagsWrap = document.createElement("div");
      tagsWrap.className = "memory-tags";
      for (const tag of item.tags || []) {
        const tagEl = document.createElement("span");
        tagEl.className = "memory-tag";
        tagEl.textContent = `#${tag}`;
        tagsWrap.appendChild(tagEl);
      }

      const metaSpan = document.createElement("span");
      const updatedLabel = item.updated_at ? formatTimestamp(item.updated_at) : "";
      const hitsLabel = typeof item.access_count === "number" ? `used: ${item.access_count}` : "";
      const scoreLabel = isSearchMode && typeof item.score === "number" ? ` · score ${item.score.toFixed(2)}` : "";
      metaSpan.textContent = `${updatedLabel}${hitsLabel ? ` · ${hitsLabel}` : ""}${scoreLabel}`;

      footer.append(tagsWrap, metaSpan);
      card.append(top, contentP, footer);
      listEl.appendChild(card);
    }

    syncControls({ connected: state.connected });
  }

  function openEditorModal(item = null) {
    editingId = item ? item.id : null;
    modalTitle.textContent = item ? "Edit Entry" : "New Memory Entry";
    contentInput.value = item ? item.content || "" : "";
    categoryInput.value = item ? item.category || "fact" : "fact";
    const desiredScope = item ? item.scope || "global" : scopeFilter.value !== "all" ? scopeFilter.value : "global";
    if (!Array.from(scopeInput.options).some((opt) => opt.value === desiredScope)) {
      const opt = document.createElement("option");
      opt.value = desiredScope;
      opt.textContent = desiredScope;
      scopeInput.appendChild(opt);
    }
    scopeInput.value = desiredScope;
    importanceInput.value = String(item ? item.importance || 3 : 3);
    keyInput.value = item && item.key ? item.key : "";
    tagsInput.value = item && Array.isArray(item.tags) ? item.tags.join(", ") : "";
    pinnedInput.checked = Boolean(item && item.pinned);
    modalEl.hidden = false;
    contentInput.focus();
  }

  function closeEditorModal() {
    modalEl.hidden = true;
    editingId = null;
  }

  function openMdModal(mode, initialText = "") {
    const isExport = mode === "export";
    mdTitleEl.textContent = isExport ? "Export Memory to Markdown" : "Import Memory from Markdown";
    mdTextarea.value = initialText;
    mdTextarea.readOnly = isExport;
    mdUploadBtn.hidden = isExport;
    mdImportSubmitBtn.hidden = isExport;
    mdCopyBtn.hidden = !isExport;
    mdDownloadBtn.hidden = !isExport;
    mdModalEl.hidden = false;
    mdTextarea.focus();
  }

  function closeMdModal() {
    mdModalEl.hidden = true;
  }

  function syncControls({ connected }) {
    const disabled = !connected;
    addBtn.disabled = disabled;
    exportBtn.disabled = disabled;
    importBtn.disabled = disabled;
    emptyAddBtn.disabled = disabled;
    modalSaveBtn.disabled = disabled;
    mdImportSubmitBtn.disabled = disabled;
    for (const btn of listEl.querySelectorAll("button[data-action]")) {
      btn.disabled = disabled;
    }
  }

  addBtn.addEventListener("click", () => openEditorModal(null));
  emptyAddBtn.addEventListener("click", () => openEditorModal(null));
  modalCloseBtn.addEventListener("click", closeEditorModal);
  modalCancelBtn.addEventListener("click", closeEditorModal);
  modalEl.addEventListener("click", (event) => {
    if (event.target === modalEl) {
      closeEditorModal();
    }
  });

  mdCloseBtn.addEventListener("click", closeMdModal);
  mdModalEl.addEventListener("click", (event) => {
    if (event.target === mdModalEl) {
      closeMdModal();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    if (!modalEl.hidden) {
      closeEditorModal();
    } else if (!mdModalEl.hidden) {
      closeMdModal();
    }
  });

  formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    const content = contentInput.value.trim();
    if (!content) {
      return;
    }
    onHideGlobalError();
    hideError();
    const payload = {
      content,
      category: categoryInput.value,
      scope: scopeInput.value,
      importance: Number(importanceInput.value) || 3,
      key: keyInput.value.trim() || null,
      tags: tagsInput.value
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean),
      pinned: pinnedInput.checked,
    };

    if (editingId) {
      sendCommand({ type: "update_memory", id: editingId, ...payload });
    } else {
      sendCommand({ type: "create_memory", ...payload });
    }
    closeEditorModal();
  });

  listEl.addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-action]");
    if (!btn || btn.disabled) {
      return;
    }
    const action = btn.dataset.action;
    const id = btn.dataset.id;
    const item = (state.memories || []).find((m) => m.id === id);
    if (!id) {
      return;
    }
    if (action === "edit" && item) {
      openEditorModal(item);
    } else if (action === "pin" && item) {
      sendCommand({ type: "update_memory", id, pinned: !item.pinned });
    } else if (action === "archive") {
      sendCommand({ type: "delete_memory", id });
    } else if (action === "restore") {
      sendCommand({ type: "restore_memory", id });
    }
  });

  searchInput.addEventListener("input", () => {
    if (searchTimer) {
      clearTimeout(searchTimer);
    }
    searchTimer = setTimeout(() => {
      requestRefresh();
    }, 220);
  });

  scopeFilter.addEventListener("change", requestRefresh);
  categoryFilter.addEventListener("change", requestRefresh);
  archivedToggle.addEventListener("change", requestRefresh);
  retryBtn.addEventListener("click", requestRefresh);

  exportBtn.addEventListener("click", () => {
    hideError();
    sendCommand({
      type: "export_memories_md",
      scope: scopeFilter.value || "all",
      include_archived: archivedToggle.checked,
    });
  });

  importBtn.addEventListener("click", () => {
    openMdModal("import", "");
  });

  mdUploadBtn.addEventListener("click", () => mdFileInput.click());
  mdFileInput.addEventListener("change", () => {
    const file = mdFileInput.files && mdFileInput.files[0];
    if (!file) {
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      mdTextarea.value = typeof reader.result === "string" ? reader.result : "";
    };
    reader.readAsText(file, "utf-8");
    mdFileInput.value = "";
  });

  mdCopyBtn.addEventListener("click", () => {
    void copyWithButtonFeedback(mdCopyBtn, mdTextarea.value);
  });

  mdDownloadBtn.addEventListener("click", () => {
    const blob = new Blob([mdTextarea.value], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "ronin-memory.md";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  });

  mdImportSubmitBtn.addEventListener("click", () => {
    const markdown = mdTextarea.value.trim();
    if (!markdown) {
      return;
    }
    const defaultScope = scopeFilter.value && scopeFilter.value !== "all" ? scopeFilter.value : "global";
    sendCommand({ type: "import_memories_md", markdown, default_scope: defaultScope });
    closeMdModal();
  });

  return {
    requestRefresh,
    render,
    syncControls,
    showError,
    handleListPayload(event) {
      if (Array.isArray(event.scopes)) {
        populateScopes(event.scopes);
      }
      state.memories = Array.isArray(event.items) ? event.items : [];
      render();
    },
    handleSearchPayload(event) {
      state.memories = Array.isArray(event.items) ? event.items : [];
      render();
    },
    handleExported(markdown) {
      openMdModal("export", markdown || "");
    },
    handleImported(event) {
      showFeedback(`Imported: ${event.imported || 0}`);
      requestRefresh();
    },
    handleSaved() {
      showFeedback("Memory saved");
      requestRefresh();
    },
    handleArchived() {
      showFeedback("Entry archived");
      requestRefresh();
    },
    handleRestored() {
      showFeedback("Entry restored");
      requestRefresh();
    },
  };
}
