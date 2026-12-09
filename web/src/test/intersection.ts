import { act } from "@testing-library/react";
import { vi } from "vitest";

export function mockIntersectionObserver() {
  const show = new Map<Element, () => void>();
  vi.stubGlobal("IntersectionObserver", class {
    private target?: Element;

    constructor(private readonly notify: (entries: Pick<IntersectionObserverEntry, "isIntersecting">[]) => void) {}

    observe(target: Element) {
      this.target = target;
      show.set(target, () => this.notify([{ isIntersecting: true }]));
    }

    disconnect() {
      if (this.target) show.delete(this.target);
    }
  });

  return (content: Element) => {
    for (let target: Element | null = content; target; target = target.parentElement) {
      const reveal = show.get(target);
      if (reveal) {
        act(reveal);
        return;
      }
    }
    throw new Error("指定内容不在任何观察区域内");
  };
}
