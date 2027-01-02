export type ThemePreference = "light" | "dark" | "system";
export type ResolvedTheme = "light" | "dark";

export const THEME_STORAGE_KEY = "workbench.theme";
export const DARK_QUERY = "(prefers-color-scheme: dark)";
export const THEME_PREFERENCES: readonly ThemePreference[] = ["light", "dark"];
export const FALLBACK_THEME: ResolvedTheme = "dark";
export const DARK_THEME_CLASS = "dark";

export function themeBootstrapScript(): string {
  const validPreferenceComparison = THEME_PREFERENCES.map(
    (preference) => `stored === ${JSON.stringify(preference)}`,
  ).join(" || ");
  return [
    "// 后端 CSP 禁止内联脚本，故以同源文件在 <head> 中同步加载。",
    "(function () {",
    "  var preference = \"system\";",
    "  try {",
    `    var stored = localStorage.getItem(${JSON.stringify(THEME_STORAGE_KEY)});`,
    `    if (${validPreferenceComparison}) preference = stored;`,
    "  } catch (e) {",
    "    // 存储不可用时按跟随系统处理。",
    "  }",
    "  var dark =",
    "    preference === \"dark\" ||",
    "    (preference === \"system\" &&",
    `      (typeof window.matchMedia !== "function" || window.matchMedia(${JSON.stringify(DARK_QUERY)}).matches));`,
    "  var root = document.documentElement;",
    `  root.classList.toggle(${JSON.stringify(DARK_THEME_CLASS)}, dark);`,
    `  root.style.colorScheme = dark ? "dark" : "light";`,
    "})();",
    "",
  ].join("\n");
}

export function readPreference(): ThemePreference {
  try {
    const stored = localStorage.getItem(THEME_STORAGE_KEY);
    return THEME_PREFERENCES.includes(stored as ThemePreference)
      ? (stored as ThemePreference)
      : "system";
  } catch {
    return "system";
  }
}

export function savePreference(preference: ThemePreference): void {
  try {
    if (preference === "system") localStorage.removeItem(THEME_STORAGE_KEY);
    else localStorage.setItem(THEME_STORAGE_KEY, preference);
  } catch {
  }
}

export function darkQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(DARK_QUERY) : null;
}

export function systemTheme(): ResolvedTheme {
  const query = darkQuery();
  return !query || query.matches ? FALLBACK_THEME : "light";
}

export function resolveTheme(preference: ThemePreference, system: ResolvedTheme): ResolvedTheme {
  return preference === "system" ? system : preference;
}

export function applyTheme(theme: ResolvedTheme): void {
  const root = document.documentElement;
  root.classList.toggle(DARK_THEME_CLASS, theme === "dark");
  root.style.colorScheme = theme;
}
