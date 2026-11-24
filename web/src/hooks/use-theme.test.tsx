import { act, renderHook } from "@testing-library/react";

import { useTheme } from "@/hooks/use-theme";
import { readPreference, resolveTheme, THEME_STORAGE_KEY } from "@/lib/theme";

/** 可控的系统配色查询，change 事件由测试手动触发。 */
function mockSystem(dark: boolean) {
  const listeners = new Set<(e: MediaQueryListEvent) => void>();
  const query = {
    matches: dark,
    addEventListener: (_: string, fn: (e: MediaQueryListEvent) => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: (e: MediaQueryListEvent) => void) => listeners.delete(fn),
  };
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => query),
  );
  return (next: boolean) => {
    query.matches = next;
    listeners.forEach((fn) => fn({ matches: next } as MediaQueryListEvent));
  };
}

afterEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.style.colorScheme = "";
  vi.unstubAllGlobals();
});

test("偏好解析：跟随系统时取系统主题，否则取偏好", () => {
  expect(resolveTheme("system", "light")).toBe("light");
  expect(resolveTheme("dark", "light")).toBe("dark");
  expect(resolveTheme("light", "dark")).toBe("light");
});

test("无效的已存取值按跟随系统处理", () => {
  localStorage.setItem(THEME_STORAGE_KEY, "sepia");
  expect(readPreference()).toBe("system");
});

test("跟随系统时随系统配色切换", () => {
  const setSystem = mockSystem(false);
  const { result } = renderHook(() => useTheme());
  expect(result.current.preference).toBe("system");
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  expect(document.documentElement.style.colorScheme).toBe("light");

  act(() => setSystem(true));
  expect(result.current.resolved).toBe("dark");
  expect(document.documentElement.classList.contains("dark")).toBe(true);
});

test("手动选择会保存并覆盖系统配色，选回系统后删除记录", () => {
  const setSystem = mockSystem(true);
  const { result } = renderHook(() => useTheme());

  act(() => result.current.setPreference("light"));
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
  act(() => setSystem(true));
  expect(document.documentElement.classList.contains("dark")).toBe(false);

  act(() => result.current.setPreference("system"));
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
});

test("无法探测系统配色时回退深色", () => {
  vi.stubGlobal("matchMedia", undefined);
  const { result } = renderHook(() => useTheme());
  expect(result.current.resolved).toBe("dark");
});

test("其他标签页修改偏好后同步", () => {
  mockSystem(false);
  const { result } = renderHook(() => useTheme());
  act(() => {
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    window.dispatchEvent(new StorageEvent("storage", { key: THEME_STORAGE_KEY }));
  });
  expect(result.current.preference).toBe("dark");
  expect(document.documentElement.classList.contains("dark")).toBe(true);
});
