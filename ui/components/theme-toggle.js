import { requireEl } from "../core/dom.js";

// Keep in sync with core/theme-boot.js, which applies the saved theme before first paint.
const STORAGE_KEY = "ronin-theme";
const DEFAULT_THEME = "dark";
const THEME_LABELS = {
  dark: "Switch to light theme",
  light: "Switch to dark theme",
};

function isTheme(value) {
  return value === "dark" || value === "light";
}

function readStoredTheme() {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return isTheme(stored) ? stored : null;
  } catch {
    return null;
  }
}

function persistTheme(theme) {
  try {
    window.localStorage.setItem(STORAGE_KEY, theme);
  } catch (err) {
    console.warn("Theme preference was not persisted:", err);
  }
}

export function createThemeToggle() {
  const button = requireEl(document, "#theme-toggle-btn");
  const root = document.documentElement;

  function currentTheme() {
    return isTheme(root.dataset.theme) ? root.dataset.theme : DEFAULT_THEME;
  }

  function render(theme) {
    root.dataset.theme = theme;
    const label = THEME_LABELS[theme];
    button.setAttribute("aria-label", label);
    button.title = label;
  }

  button.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    render(next);
    persistTheme(next);
  });

  render(readStoredTheme() ?? currentTheme());

  return { currentTheme };
}
