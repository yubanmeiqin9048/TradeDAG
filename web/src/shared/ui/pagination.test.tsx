import { cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  clampPage,
  DEFAULT_PAGE_SIZE_OPTIONS,
  paginateItems,
  PaginationBar,
  usePagination,
} from "./pagination";

afterEach(cleanup);

describe("clampPage", () => {
  it("将页码钳制到 1..totalPages 并处理非法值与小数", () => {
    expect(clampPage(2, 120, 50)).toBe(2);
    expect(clampPage(0, 120, 50)).toBe(1);
    expect(clampPage(-5, 120, 50)).toBe(1);
    expect(clampPage(9, 120, 50)).toBe(3);
    expect(clampPage(2.9, 120, 50)).toBe(2);
    expect(clampPage(3, 0, 50)).toBe(1);
    expect(clampPage(Number.NaN, 120, 50)).toBe(1);
    expect(clampPage(Number.POSITIVE_INFINITY, 120, 50)).toBe(1);
    expect(clampPage(Number.NEGATIVE_INFINITY, 120, 50)).toBe(1);
    expect(clampPage(2, Number.NaN, 0)).toBe(1);
    expect(clampPage(5, 10, 0)).toBe(5);
    expect(clampPage(5, 10, Number.NaN)).toBe(5);
  });
});

describe("paginateItems", () => {
  it("按钳制后的页码与正整数 pageSize 切片", () => {
    const items = [1, 2, 3, 4, 5, 6, 7];
    expect(paginateItems(items, 1, 3)).toEqual([1, 2, 3]);
    expect(paginateItems(items, 2, 3)).toEqual([4, 5, 6]);
    expect(paginateItems(items, 3, 3)).toEqual([7]);
    expect(paginateItems(items, 99, 3)).toEqual([7]);
    expect(paginateItems(items, 0, 3)).toEqual([1, 2, 3]);
    expect(paginateItems([], 2, 3)).toEqual([]);
    expect(paginateItems(items, 2, 0)).toEqual([2]);
  });
});

describe("usePagination", () => {
  it("暴露默认常量与默认 pageSize=50", () => {
    expect(DEFAULT_PAGE_SIZE_OPTIONS).toEqual([20, 50, 100]);
    const { result } = renderHook(() => usePagination());
    expect(result.current.page).toBe(1);
    expect(result.current.pageSize).toBe(50);
    expect(result.current.offset).toBe(0);
  });

  it("通过状态操作正确维护 page、pageSize 与 offset", async () => {
    const user = userEvent.setup();
    function HookHarness() {
      const p = usePagination({ initialPageSize: 20 });
      return (
        <div>
          <span data-testid="state">
            {p.page}:{p.pageSize}:{p.offset}
          </span>
          <button type="button" onClick={() => p.setPage(3.8)}>
            go3
          </button>
          <button type="button" onClick={() => p.setPage(0)}>
            go0
          </button>
          <button type="button" onClick={() => p.setPage(Number.NaN)}>
            goNaN
          </button>
          <button type="button" onClick={() => p.setPageSize(50)}>
            size50
          </button>
          <button type="button" onClick={() => p.setPageSize(0)}>
            size0
          </button>
          <button type="button" onClick={() => p.resetPage()}>
            reset
          </button>
        </div>
      );
    }

    render(<HookHarness />);
    expect(screen.getByTestId("state")).toHaveTextContent("1:20:0");

    await user.click(screen.getByRole("button", { name: "go3" }));
    expect(screen.getByTestId("state")).toHaveTextContent("3:20:40");

    await user.click(screen.getByRole("button", { name: "goNaN" }));
    expect(screen.getByTestId("state")).toHaveTextContent("3:20:40");

    await user.click(screen.getByRole("button", { name: "size0" }));
    expect(screen.getByTestId("state")).toHaveTextContent("3:20:40");

    await user.click(screen.getByRole("button", { name: "size50" }));
    expect(screen.getByTestId("state")).toHaveTextContent("1:50:0");

    await user.click(screen.getByRole("button", { name: "go3" }));
    expect(screen.getByTestId("state")).toHaveTextContent("3:50:100");

    await user.click(screen.getByRole("button", { name: "go0" }));
    expect(screen.getByTestId("state")).toHaveTextContent("1:50:0");

    await user.click(screen.getByRole("button", { name: "go3" }));
    await user.click(screen.getByRole("button", { name: "reset" }));
    expect(screen.getByTestId("state")).toHaveTextContent("1:50:0");
  });

  it("scopeKey 变化在当次渲染同步重置为第 1 页，且切回原 scope 不恢复旧页码", async () => {
    const user = userEvent.setup();
    const observed: Array<{ scope: string; page: number; offset: number }> = [];

    function ScopeHarness({ scopeKey }: { scopeKey: string }) {
      const p = usePagination({ initialPageSize: 25, scopeKey });
      observed.push({ scope: scopeKey, page: p.page, offset: p.offset });
      return (
        <div>
          <span data-testid="state">
            {scopeKey}:{p.page}:{p.offset}
          </span>
          <button type="button" onClick={() => p.setPage(4)}>
            go4
          </button>
        </div>
      );
    }

    const { rerender } = render(<ScopeHarness scopeKey="wf-a" />);
    await user.click(screen.getByRole("button", { name: "go4" }));
    expect(screen.getByTestId("state")).toHaveTextContent("wf-a:4:75");

    observed.length = 0;
    rerender(<ScopeHarness scopeKey="wf-b" />);
    expect(observed[0]).toEqual({ scope: "wf-b", page: 1, offset: 0 });
    expect(screen.getByTestId("state")).toHaveTextContent("wf-b:1:0");

    rerender(<ScopeHarness scopeKey="wf-a" />);
    expect(screen.getByTestId("state")).toHaveTextContent("wf-a:1:0");
  });

  it("resetDeps 使用元素浅相等比较：新引用同值不重置，值变化时重置为第 1 页", async () => {
    const user = userEvent.setup();

    function DepsHarness({ filter, sort }: { filter: string; sort: string }) {
      const p = usePagination({ initialPageSize: 20, resetDeps: [filter, sort] });
      return (
        <div>
          <span data-testid="page">{p.page}</span>
          <button type="button" onClick={() => p.setPage(3)}>
            go3
          </button>
        </div>
      );
    }

    const { rerender } = render(<DepsHarness filter="all" sort="desc" />);
    await user.click(screen.getByRole("button", { name: "go3" }));
    expect(screen.getByTestId("page")).toHaveTextContent("3");

    rerender(<DepsHarness filter="all" sort="desc" />);
    expect(screen.getByTestId("page")).toHaveTextContent("3");

    rerender(<DepsHarness filter="buy" sort="desc" />);
    expect(screen.getByTestId("page")).toHaveTextContent("1");
  });
});

describe("PaginationBar", () => {
  it("total === 0 且 page === 1 且无 leadingExtra 时隐藏；有 leadingExtra 或 page > 1 时显示", () => {
    const onPageChange = vi.fn();
    const { container, rerender } = render(
      <PaginationBar page={1} pageSize={50} total={0} onPageChange={onPageChange} />,
    );
    expect(container.firstChild).toBeNull();
    expect(onPageChange).not.toHaveBeenCalled();

    rerender(
      <PaginationBar
        page={1}
        pageSize={50}
        total={0}
        leadingExtra={<span>附加操作</span>}
        onPageChange={onPageChange}
      />,
    );
    expect(screen.getByText((_, node) => node?.tagName === "SPAN" && node.textContent === "共 0 条")).toBeInTheDocument();
    expect(screen.getByText("附加操作")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();

    rerender(
      <PaginationBar
        page={1}
        pageSize={50}
        total={0}
        extra={<span>已选 2 项</span>}
        onPageChange={onPageChange}
      />,
    );
    expect(screen.getByText("已选 2 项")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();

    rerender(<PaginationBar page={3} pageSize={50} total={0} onPageChange={onPageChange} />);
    expect(screen.getByText((_, node) => node?.tagName === "SPAN" && node.textContent === "共 0 条")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenCalledWith(1);
  });

  it("正确渲染范围摘要（正常页、itemCount 末页、自定义 unitLabel）", () => {
    const onPageChange = vi.fn();
    const { rerender } = render(
      <PaginationBar page={1} pageSize={50} total={120} onPageChange={onPageChange} />,
    );
    expect(
      screen.getByText((_, node) => node?.tagName === "SPAN" && node.textContent === "第 1–50 条，共 120 条"),
    ).toBeInTheDocument();

    rerender(
      <PaginationBar
        page={3}
        pageSize={50}
        total={120}
        itemCount={15}
        unitLabel="笔"
        onPageChange={onPageChange}
      />,
    );
    expect(
      screen.getByText((_, node) => node?.tagName === "SPAN" && node.textContent === "第 101–115 笔，共 120 笔"),
    ).toBeInTheDocument();
  });

  it("上一页与下一页的点击和禁用状态正确，disabled 会禁用全部控件", async () => {
    const user = userEvent.setup();
    const onPageChange = vi.fn();
    const { rerender } = render(
      <PaginationBar
        page={1}
        pageSize={50}
        total={150}
        onPageChange={onPageChange}
        onPageSizeChange={vi.fn()}
      />,
    );

    const prev = screen.getByRole("button", { name: "上一页" });
    const next = screen.getByRole("button", { name: "下一页" });
    expect(prev).toBeDisabled();
    expect(next).toBeEnabled();

    await user.click(next);
    expect(onPageChange).toHaveBeenCalledWith(2);

    onPageChange.mockClear();
    rerender(
      <PaginationBar
        page={2}
        pageSize={50}
        total={150}
        onPageChange={onPageChange}
        onPageSizeChange={vi.fn()}
      />,
    );
    expect(prev).toBeEnabled();
    expect(next).toBeEnabled();
    await user.click(prev);
    expect(onPageChange).toHaveBeenCalledWith(1);
    await user.click(next);
    expect(onPageChange).toHaveBeenCalledWith(3);

    rerender(
      <PaginationBar
        page={3}
        pageSize={50}
        total={150}
        onPageChange={onPageChange}
        onPageSizeChange={vi.fn()}
      />,
    );
    expect(prev).toBeEnabled();
    expect(next).toBeDisabled();

    rerender(
      <PaginationBar
        page={2}
        pageSize={50}
        total={150}
        disabled
        onPageChange={onPageChange}
        onPageSizeChange={vi.fn()}
      />,
    );
    expect(prev).toBeDisabled();
    expect(next).toBeDisabled();
    expect(screen.getByRole("textbox", { name: "跳转页码" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "每页条数" })).toBeDisabled();
  });

  it("通过 Base UI Select 切换每页条数并自动合并排序当前 pageSize", async () => {
    const user = userEvent.setup();
    const onPageSizeChange = vi.fn();

    render(
      <PaginationBar
        page={1}
        pageSize={30}
        total={200}
        onPageChange={vi.fn()}
        onPageSizeChange={onPageSizeChange}
      />,
    );

    const trigger = screen.getByRole("combobox", { name: "每页条数" });
    expect(trigger).toHaveTextContent("30 条/页");
    await user.click(trigger);

    const options = await screen.findAllByRole("option");
    expect(options.map((el) => el.textContent)).toEqual([
      "20 条/页",
      "30 条/页",
      "50 条/页",
      "100 条/页",
    ]);

    await user.click(screen.getByRole("option", { name: "100 条/页" }));
    expect(onPageSizeChange).toHaveBeenCalledWith(100);
  });

  it("跳转页码支持回车、失焦、越界钳制、非法输入回退以及单页禁用", async () => {
    const user = userEvent.setup();
    function JumpHarness({ total = 250 }: { total?: number }) {
      const [page, setPage] = useState(1);
      return (
        <div>
          <span data-testid="current-page">{page}</span>
          <PaginationBar page={page} pageSize={50} total={total} onPageChange={setPage} />
        </div>
      );
    }

    const { rerender } = render(<JumpHarness />);
    const input = screen.getByRole("textbox", { name: "跳转页码" });
    expect(input).toHaveValue("1");

    fireEvent.change(input, { target: { value: "3" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("current-page")).toHaveTextContent("3");
    expect(input).toHaveValue("3");

    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: "4" } });
    fireEvent.blur(input);
    expect(screen.getByTestId("current-page")).toHaveTextContent("4");
    expect(input).toHaveValue("4");

    fireEvent.change(input, { target: { value: "99" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("current-page")).toHaveTextContent("5");
    expect(input).toHaveValue("5");

    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("current-page")).toHaveTextContent("1");
    expect(input).toHaveValue("1");

    fireEvent.change(input, { target: { value: "-3" } });
    fireEvent.blur(input);
    expect(screen.getByTestId("current-page")).toHaveTextContent("1");
    expect(input).toHaveValue("1");

    const onSamePage = vi.fn();
    const { unmount } = render(
      <PaginationBar page={2} pageSize={50} total={250} onPageChange={onSamePage} />,
    );
    const sameInputs = screen.getAllByRole("textbox", { name: "跳转页码" });
    fireEvent.keyDown(sameInputs[sameInputs.length - 1], { key: "Enter" });
    expect(onSamePage).not.toHaveBeenCalled();
    unmount();

    fireEvent.change(input, { target: { value: "abc" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("current-page")).toHaveTextContent("1");
    expect(input).toHaveValue("1");

    fireEvent.change(input, { target: { value: "2.5" } });
    fireEvent.blur(input);
    expect(screen.getByTestId("current-page")).toHaveTextContent("1");
    expect(input).toHaveValue("1");

    await user.click(screen.getByRole("button", { name: "下一页" }));
    expect(input).toHaveValue("2");

    rerender(<JumpHarness total={10} />);
    expect(screen.getByRole("textbox", { name: "跳转页码" })).toBeDisabled();
    expect(screen.queryByRole("combobox", { name: "每页条数" })).not.toBeInTheDocument();
  });

  it("total 缩减导致当前页超出总页数时自动回调钳制", () => {
    const onPageChange = vi.fn();
    const { rerender } = render(
      <PaginationBar page={4} pageSize={20} total={80} onPageChange={onPageChange} />,
    );
    expect(onPageChange).not.toHaveBeenCalled();

    rerender(<PaginationBar page={4} pageSize={20} total={30} onPageChange={onPageChange} />);
    expect(onPageChange).toHaveBeenCalledWith(2);

    onPageChange.mockClear();
    rerender(<PaginationBar page={2} pageSize={20} total={0} onPageChange={onPageChange} />);
    expect(onPageChange).toHaveBeenCalledWith(1);
  });

  it("compact 密度应用紧凑间距与 h-6 控件高度", () => {
    const { container } = render(
      <PaginationBar
        page={1}
        pageSize={20}
        total={100}
        density="compact"
        onPageChange={vi.fn()}
        onPageSizeChange={vi.fn()}
      />,
    );

    const root = container.firstElementChild as HTMLElement;
    expect(root.className).toContain("px-2.5");
    expect(root.className).toContain("py-1.5");
    expect(screen.getByRole("button", { name: "上一页" }).className).toContain("h-6");
    expect(screen.getByRole("button", { name: "下一页" }).className).toContain("h-6");
    expect(screen.getByRole("textbox", { name: "跳转页码" }).className).toContain("h-6");
    expect(screen.getByRole("combobox", { name: "每页条数" }).className).toContain("h-6");
  });
});
