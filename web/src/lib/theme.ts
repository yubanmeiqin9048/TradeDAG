/**
 * 界面主题：浅色、深色或跟随系统。
 *
 * 偏好存于 localStorage（键 `workbench.theme`），未保存即跟随系统；深色通过 `<html class="dark">` 生效。
 * public/theme-init.js 在首屏前按同一规则预先应用，两处规则须保持一致。
 */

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

/**
 * 读取已保存的偏好；未保存、取值无效或存储不可用时返回 `system`。
 */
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

/**
 * 保存偏好；`system` 删除记录，使后续访问继续跟随系统。存储不可用时静默放弃，仅本次生效。
 */
export function savePreference(preference: ThemePreference): void {
  try {
    if (preference === "system") localStorage.removeItem(THEME_STORAGE_KEY);
    else localStorage.setItem(THEME_STORAGE_KEY, preference);
  } catch {
    // 隐私模式等场景下写入失败，不影响当前页面切换。
  }
}

/**
 * 系统配色查询；运行环境不支持 matchMedia 时返回 `null`。
 */
export function darkQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(DARK_QUERY) : null;
}

/**
 * 当前系统主题；无法探测时回退深色，与本产品原有外观一致。
 */
export function systemTheme(): ResolvedTheme {
  const query = darkQuery();
  return !query || query.matches ? FALLBACK_THEME : "light";
}

/**
 * 把偏好解析为实际主题。
 *
 * :param preference: 用户偏好。
 * :param system: 当前系统主题，仅在偏好为 `system` 时使用。
 * :return: 实际应用的主题。
 */
export function resolveTheme(preference: ThemePreference, system: ResolvedTheme): ResolvedTheme {
  return preference === "system" ? system : preference;
}

/**
 * 在根元素上应用主题：切换 `dark` 类并同步 `color-scheme`，让原生控件和滚动条随之变化。
 */
export function applyTheme(theme: ResolvedTheme): void {
  const root = document.documentElement;
  root.classList.toggle(DARK_THEME_CLASS, theme === "dark");
  root.style.colorScheme = theme;
}
