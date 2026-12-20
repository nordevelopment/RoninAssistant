const buttonFeedbackState = new WeakMap();

function legacyCopyText(text) {
  const activeElement = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const selection = window.getSelection();
  const savedRanges = [];
  if (selection) {
    for (let i = 0; i < selection.rangeCount; i += 1) {
      savedRanges.push(selection.getRangeAt(i).cloneRange());
    }
  }

  const textarea = document.createElement("textarea");
  textarea.className = "clipboard-buffer";
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.setAttribute("aria-hidden", "true");
  document.body.appendChild(textarea);

  let ok = false;
  try {
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  } finally {
    textarea.remove();
    if (selection) {
      selection.removeAllRanges();
      for (const range of savedRanges) {
        selection.addRange(range);
      }
    }
    if (activeElement && document.contains(activeElement)) {
      activeElement.focus({ preventScroll: true });
    }
  }
  return ok;
}

export async function copyText(text) {
  const value = String(text ?? "");
  if (!value) {
    return false;
  }
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch {
      // Fall back to execCommand when WebView2 or non-secure context rejects Clipboard API.
    }
  }
  return legacyCopyText(value);
}

export async function copyWithButtonFeedback(
  button,
  text,
  { copiedLabel = "Copied", errorLabel = "Failed", durationMs = 1400 } = {},
) {
  if (!(button instanceof HTMLElement)) {
    return false;
  }
  let state = buttonFeedbackState.get(button);
  if (!state) {
    state = { defaultLabel: button.textContent || "Copy", timerId: null };
    buttonFeedbackState.set(button, state);
  }
  if (state.timerId !== null) {
    clearTimeout(state.timerId);
    state.timerId = null;
  }

  const copied = await copyText(text);
  button.textContent = copied ? copiedLabel : errorLabel;
  button.classList.toggle("is-copied", copied);

  state.timerId = setTimeout(() => {
    button.textContent = state.defaultLabel;
    button.classList.remove("is-copied");
    state.timerId = null;
  }, durationMs);

  return copied;
}

export function bindCodeCopyDelegation(root = document) {
  root.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) {
      return;
    }
    const copyBtn = target.closest(".copy-code-btn");
    if (!copyBtn) {
      return;
    }
    const codeEl = copyBtn.closest(".code-block")?.querySelector("pre code");
    if (!codeEl) {
      return;
    }
    void copyWithButtonFeedback(copyBtn, codeEl.textContent || "");
  });
}
