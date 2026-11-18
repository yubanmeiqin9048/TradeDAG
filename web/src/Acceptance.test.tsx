import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Acceptance from "./Acceptance";

test("验收清单读取显示加载，实际错误可在原位置重试", async () => {
  let offline = true;
  vi.stubGlobal("fetch", vi.fn(async () => offline ? { ok: false, status: 503, json: async () => ({ detail: "验收证据暂不可读" }) } : { ok: true, json: async () => ({ sources: [{ key: "source", name: "历史来源", available: false, items: [] }], markets: [], terminals: [] }) }));
  render(<Acceptance />);
  expect(screen.getByLabelText("正在读取验收清单")).toHaveAttribute("aria-busy", "true");
  expect(await screen.findByRole("alert")).toHaveTextContent("验收证据暂不可读");
  offline = false;
  fireEvent.click(screen.getByRole("button", { name: "重试验收清单" }));
  const details = await screen.findByText("详细验收证据");
  const source = screen.getByText(/历史来源 · 专项记录待补充/);
  expect(source).not.toBeVisible();
  fireEvent.click(details);
  expect(source).toBeVisible();
});
