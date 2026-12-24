/** The colour theme: the system's, or the one chosen in the user menu and kept in this browser. */
export type Theme = "system" | "light" | "dark";

const KEY = "retrivex-theme";
const CHANGED = "retrivex-theme-change";

/** Run in `<head>`, before the first paint, so the wrong theme is never shown. */
export const THEME_SCRIPT = `(function(){try{var t=localStorage.getItem("${KEY}");if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t)}catch(e){}})()`;

export function storedTheme(): Theme {
  try {
    const value = window.localStorage.getItem(KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

export function applyTheme(theme: Theme): void {
  const root = document.documentElement;
  if (theme === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", theme);
}

export function setTheme(theme: Theme): void {
  try {
    if (theme === "system") window.localStorage.removeItem(KEY);
    else window.localStorage.setItem(KEY, theme);
  } catch {
    // Storage is blocked: the choice lasts until the page is loaded again.
  }
  applyTheme(theme);
  window.dispatchEvent(new CustomEvent(CHANGED, { detail: theme }));
}

/** For `useSyncExternalStore`; also follows a choice made in another tab. */
export function subscribeTheme(onChange: () => void): () => void {
  const fromOtherTab = (event: StorageEvent) => {
    if (event.key !== KEY && event.key !== null) return;
    applyTheme(storedTheme());
    onChange();
  };
  window.addEventListener(CHANGED, onChange);
  window.addEventListener("storage", fromOtherTab);
  return () => {
    window.removeEventListener(CHANGED, onChange);
    window.removeEventListener("storage", fromOtherTab);
  };
}
