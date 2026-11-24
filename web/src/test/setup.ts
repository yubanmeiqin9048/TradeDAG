import "@testing-library/jest-dom/vitest";

/**
 * Node 25+ 自带全局 localStorage，未指定 --localstorage-file 时为 undefined，并遮蔽 jsdom 的实现。
 * 缺失时补一个内存版 Storage，仅用于测试。
 */
class MemoryStorage implements Storage {
  #items = new Map<string, string>();

  get length(): number {
    return this.#items.size;
  }

  clear(): void {
    this.#items.clear();
  }

  getItem(key: string): string | null {
    return this.#items.get(key) ?? null;
  }

  key(index: number): string | null {
    return [...this.#items.keys()][index] ?? null;
  }

  removeItem(key: string): void {
    this.#items.delete(key);
  }

  setItem(key: string, value: string): void {
    this.#items.set(key, String(value));
  }
}

for (const name of ["localStorage", "sessionStorage"] as const) {
  if (!globalThis[name]) {
    const storage = new MemoryStorage();
    for (const target of new Set<object>([globalThis, window])) {
      Object.defineProperty(target, name, { configurable: true, value: storage });
    }
  }
}
