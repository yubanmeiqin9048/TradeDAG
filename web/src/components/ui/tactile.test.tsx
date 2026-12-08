import { act, fireEvent, render, screen } from "@testing-library/react";

import { Button } from "@/components/ui/button";
import { CopyableId } from "@/components/ui/copy-button";
import { RefreshButton } from "@/components/ui/refresh-button";
import { TooltipProvider } from "@/components/ui/tooltip";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("Button pending 自动禁用、标记 aria-busy 并替换执行中文案", () => {
  render(
    <Button variant="primary" pending pendingText="保存中…">
      保存配置
    </Button>,
  );
  const btn = screen.getByRole("button", { name: "保存中…" });
  expect(btn).toBeDisabled();
  expect(btn).toHaveAttribute("aria-busy", "true");
});

it("RefreshButton 对瞬时返回的本机查询保持最小旋转驻留并切换为完成态", async () => {
  vi.useFakeTimers();
  const onRefresh = vi.fn().mockResolvedValue(true);

  render(
    <TooltipProvider>
      <RefreshButton label="刷新列表" minSpinMs={360} onRefresh={onRefresh} />
    </TooltipProvider>,
  );

  const btn = screen.getByRole("button", { name: "刷新列表" });
  await act(async () => {
    fireEvent.click(btn);
    await Promise.resolve();
  });

  expect(onRefresh).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "刷新中…" })).toHaveAttribute("aria-busy", "true");

  await act(async () => {
    vi.advanceTimersByTime(360);
    await Promise.resolve();
  });
  expect(screen.getByRole("button", { name: "已刷新" })).toBeInTheDocument();

  await act(async () => {
    vi.advanceTimersByTime(700);
  });
  expect(screen.getByRole("button", { name: "刷新列表" })).toBeInTheDocument();
});

it("CopyableId 点击后原位写入剪贴板并切换为已复制高亮态", async () => {
  vi.useFakeTimers();
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.assign(navigator, { clipboard: { writeText } });

  render(
    <TooltipProvider>
      <CopyableId value="plan-1234567890" prefix="P-" label="计划编号" />
    </TooltipProvider>,
  );

  const btn = screen.getByRole("button", { name: "复制计划编号" });
  await act(async () => {
    fireEvent.click(btn);
    await Promise.resolve();
  });

  expect(writeText).toHaveBeenCalledWith("plan-1234567890");
  expect(btn.className).toContain("text-ok-fg");

  act(() => vi.advanceTimersByTime(1300));
  expect(btn.className).not.toContain("text-ok-fg");
});
