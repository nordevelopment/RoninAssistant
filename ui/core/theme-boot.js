// Classic blocking script: applies the saved theme before first paint so a light-theme
// user never sees a dark flash. Keep STORAGE_KEY in sync with components/theme-toggle.js.
(function applySavedTheme() {
  var STORAGE_KEY = "ronin-theme";
  var theme = "dark";
  try {
    var stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "light" || stored === "dark") {
      theme = stored;
    }
  } catch (_storageUnavailable) {
    // Storage can be blocked by the host webview; the default theme is the intended fallback.
  }
  document.documentElement.dataset.theme = theme;
})();
