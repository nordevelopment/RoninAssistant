import { requireEl } from "../core/dom.js";

const DEFAULT_THEME = "dark";
const THEME_API_URL = "/api/theme";
const THEME_LABELS = {
  dark: "Switch to light theme",
  light: "Switch to dark theme",
};

function isTheme(value) {
  return value === "dark" || value === "light";
}

export function createThemeToggle() {
  const button = requireEl(document, "#theme-toggle-btn");
  const root = document.documentElement;
  let persistSeq = 0;

  function currentTheme() {
    return isTheme(root.dataset.theme) ? root.dataset.theme : DEFAULT_THEME;
  }

  function render(theme) {
    const safeTheme = isTheme(theme) ? theme : DEFAULT_THEME;
    root.dataset.theme = safeTheme;
    const label = THEME_LABELS[safeTheme];
    button.setAttribute("aria-label", label);
    button.title = label;
  }

  async function persistTheme(theme, seq) {
    try {
      const response = await fetch(THEME_API_URL, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ theme }),
      });
      if (!response.ok) {
        console.warn("Theme preference was not persisted:", response.status);
        return;
      }
      const payload = await response.json();
      if (seq === persistSeq && isTheme(payload?.theme)) {
        render(payload.theme);
      }
    } catch (err) {
      console.warn("Theme preference was not persisted:", err);
    }
  }

  button.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    render(next);
    persistSeq += 1;
    void persistTheme(next, persistSeq);
  });

  render(currentTheme());

  return {
    currentTheme,
    applyTheme(theme) {
      if (isTheme(theme)) {
        persistSeq += 1;
        render(theme);
      }
    },
  };
}
