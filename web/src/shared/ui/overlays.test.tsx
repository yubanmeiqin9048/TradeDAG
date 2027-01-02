import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { ConfirmDialog } from "./alert-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
} from "./dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "./popover";
import { Sheet, SheetBody, SheetContent, SheetHeader, SheetTitle } from "./sheet";
import { toast, Toaster } from "./toast";

afterEach(cleanup);

it("危险确认优先聚焦取消，提交中禁止 Escape 和重复操作，完成后允许再次关闭", async () => {
  const onOpenChange = vi.fn();
  const onConfirm = vi.fn();
  const dialog = (pending: boolean) => (
    <ConfirmDialog
      open
      tone="danger"
      title="归档交易单元？"
      description="将停止生成新计划。"
      details={<a href="#details">核对历史记录</a>}
      onOpenChange={onOpenChange}
      onConfirm={onConfirm}
      pending={pending}
    />
  );
  const { rerender } = render(dialog(false));
  const popup = screen.getByRole("alertdialog", { name: "归档交易单元？" });
  expect(popup).toHaveAccessibleDescription("将停止生成新计划。");
  expect(popup.className).toContain("grid-cols-1");
  expect(popup.className).toContain("*:min-w-0");
  expect(screen.getByRole("link", { name: "核对历史记录" }).parentElement?.className).toContain("min-w-0");
  const cancel = screen.getByRole("button", { name: "取消" });
  await waitFor(() => expect(cancel).toHaveFocus());

  rerender(dialog(true));
  expect(cancel).toBeDisabled();
  const confirm = screen.getByRole("button", { name: "处理中…" });
  expect(confirm).toBeDisabled();
  fireEvent.click(cancel);
  fireEvent.click(confirm);
  fireEvent.keyDown(popup, { key: "Escape" });
  expect(onOpenChange).not.toHaveBeenCalled();
  expect(onConfirm).not.toHaveBeenCalled();

  rerender(dialog(false));
  fireEvent.keyDown(popup, { key: "Escape" });
  expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
});

it("抽屉由根方向决定滑动方向，默认聚焦容器而非关闭按钮", async () => {
  const drawer = (side?: "left" | "right") => (
    <Sheet defaultOpen side={side}>
      <SheetContent>
        <SheetHeader><SheetTitle>交易详情</SheetTitle></SheetHeader>
        <SheetBody>委托明细</SheetBody>
      </SheetContent>
    </Sheet>
  );
  const { rerender } = render(drawer());
  const popup = screen.getByRole("dialog", { name: "交易详情" });
  expect(popup).toHaveAttribute("data-swipe-direction", "right");
  await waitFor(() => expect(popup).toHaveFocus());
  rerender(drawer("left"));
  expect(popup).toHaveAttribute("data-swipe-direction", "left");
  fireEvent.click(screen.getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(popup).not.toBeInTheDocument());
});

it("浮层合并外部 ref 与容器焦点，并支持显式指定首焦点", async () => {
  const ref = createRef<HTMLDivElement>();
  const input = createRef<HTMLInputElement>();
  const popup = (customFocus: boolean) => (
    <Popover>
      <PopoverTrigger>筛选</PopoverTrigger>
      <PopoverContent ref={ref} render={<section />} {...(customFocus ? { initialFocus: input } : {})}>
        <input ref={input} aria-label="交易单元" />
      </PopoverContent>
    </Popover>
  );
  const { rerender } = render(popup(false));
  const trigger = screen.getByRole("button", { name: "筛选" });
  fireEvent.click(trigger);
  await waitFor(() => expect(ref.current).toHaveFocus());
  expect(ref.current?.className).toContain("max-w-[calc(100vw-1rem)]");
  expect(ref.current?.className).toContain("max-h-(--available-height)");
  fireEvent.keyDown(ref.current!, { key: "Escape" });
  await waitFor(() => expect(ref.current).toBeNull());
  rerender(popup(true));
  fireEvent.click(trigger);
  await waitFor(() => expect(input.current).toHaveFocus());
});

it("菜单支持独立虚拟锚点、分组名称与 Escape 关闭", async () => {
  const anchor = { getBoundingClientRect: vi.fn(() => new DOMRect(90, 120, 0, 0)) };
  render(
    <DropdownMenu defaultOpen>
      <DropdownMenuContent anchor={anchor}>
        <DropdownMenuGroup>
          <DropdownMenuLabel>节点操作</DropdownMenuLabel>
          <DropdownMenuItem>复制</DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>,
  );
  const menu = screen.getByRole("menu");
  await waitFor(() => expect(anchor.getBoundingClientRect).toHaveBeenCalled());
  expect(screen.getByRole("group", { name: "节点操作" })).toContainElement(
    screen.getByRole("menuitem", { name: "复制" }),
  );
  fireEvent.keyDown(menu, { key: "Escape" });
  await waitFor(() => expect(menu).not.toBeInTheDocument());
});

it("轻提示右滑跟随指针，松手后仅移除滑动项", async () => {
  render(<Toaster />);
  act(() => {
    toast.info("保留提示");
    toast.success("已保存", "公式定义");
  });
  const saved = screen.getByRole("dialog", { name: "已保存" });
  expect(saved).toHaveAttribute("data-type", "ok");
  expect(saved).toHaveAccessibleDescription("公式定义");
  fireEvent.pointerDown(saved, { clientX: 10 });
  fireEvent.pointerMove(saved, { clientX: 15 });
  fireEvent.pointerMove(saved, { clientX: 115 });
  expect(saved).toHaveAttribute("data-swiping");
  expect(saved.style.getPropertyValue("--toast-swipe-movement-x")).toBe("100px");
  fireEvent.pointerUp(saved, { clientX: 115 });
  await waitFor(() => expect(saved).not.toBeInTheDocument());
  expect(screen.getByRole("dialog", { name: "保留提示" })).toBeInTheDocument();
});
