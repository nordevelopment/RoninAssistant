export function formatDuration(seconds) {
  if (typeof seconds !== "number" || Number.isNaN(seconds)) {
    return "";
  }
  return `${seconds.toFixed(2)}s`;
}

export function formatTimestamp(ts) {
  if (typeof ts !== "number") {
    return "";
  }
  return new Date(ts * 1000).toLocaleString("en-US", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatLogTime(ts) {
  if (typeof ts !== "number") {
    return "";
  }
  return new Date(ts * 1000).toLocaleTimeString("en-US", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function showInlineFeedback(el, message) {
  el.textContent = message;
  el.hidden = false;
  setTimeout(() => {
    if (el.textContent === message) {
      el.hidden = true;
    }
  }, 3000);
}

