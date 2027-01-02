import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  compareNullable,
  DataTable,
  DataTableBody,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
  nextSortState,
  SortableHead,
  SortOrderToggle,
} from "./table";

afterEach(cleanup);

describe("nextSortState", () => {
  it("点击当前排序列在 desc 与 asc 间切换，切换新列使用 defaultOrder", () => {
    expect(nextSortState({ sort: "time", order: "desc" }, "time")).toEqual({
      sort: "time",
      order: "asc",
    });
    expect(nextSortState({ sort: "time", order: "asc" }, "time")).toEqual({
      sort: "time",
      order: "desc",
    });
    expect(nextSortState({ sort: "time", order: "asc" }, "amount")).toEqual({
      sort: "amount",
      order: "desc",
    });
    expect(nextSortState({ sort: "time", order: "desc" }, "symbol", "asc")).toEqual({
      sort: "symbol",
      order: "asc",
    });
  });
});

describe("compareNullable", () => {
  it("null 与 undefined 在升序与降序下始终排在末尾", () => {
    const numCmp = (x: number, y: number) => x - y;
    const values = [null, 3, 1, 2, null];

    expect([...values].sort((a, b) => compareNullable(a, b, numCmp, "asc"))).toEqual([
      1,
      2,
      3,
      null,
      null,
    ]);
    expect([...values].sort((a, b) => compareNullable(a, b, numCmp, "desc"))).toEqual([
      3,
      2,
      1,
      null,
      null,
    ]);

    expect(compareNullable(undefined, 1, numCmp, "asc")).toBeGreaterThan(0);
    expect(compareNullable(undefined, 1, numCmp, "desc")).toBeGreaterThan(0);
    expect(compareNullable(1, undefined, numCmp, "asc")).toBeLessThan(0);
    expect(compareNullable(1, undefined, numCmp, "desc")).toBeLessThan(0);
    expect(compareNullable(null, undefined, numCmp, "asc")).toBe(0);
    expect(compareNullable(undefined, null, numCmp, "desc")).toBe(0);
    expect(compareNullable(5, 5, numCmp, "desc")).toBe(0);
  });
});

describe("DataTable", () => {
  it("默认自带横向滚动容器，支持通过 containerClassName 切换为双向滚动容器", () => {
    const { rerender } = render(
      <DataTable>
        <tbody>
          <tr>
            <td>行</td>
          </tr>
        </tbody>
      </DataTable>,
    );

    const table = screen.getByRole("table");
    expect(table.parentElement?.className).toContain("w-full");
    expect(table.parentElement?.className).toContain("overflow-x-auto");

    rerender(
      <DataTable containerClassName="max-h-[300px] overflow-auto">
        <tbody>
          <tr>
            <td>行</td>
          </tr>
        </tbody>
      </DataTable>,
    );

    const mergedContainer = screen.getByRole("table").parentElement!;
    expect(mergedContainer.className).toContain("max-h-[300px]");
    expect(mergedContainer.className).toContain("overflow-auto");
    expect(mergedContainer.className).not.toContain("overflow-x-auto");
  });

  it("表头统一通过单元格内阴影绘制底部分隔线，且可交互数据行暴露 group/row 同步吸左列悬停底色", () => {
    render(
      <DataTable>
        <DataTableHeader>
          <tr>
            <DataTableHead>列一</DataTableHead>
            <DataTableHead>列二</DataTableHead>
          </tr>
        </DataTableHeader>
        <DataTableBody>
          <DataTableRow>
            <td>A</td>
            <td>B</td>
          </DataTableRow>
          <DataTableRow interactive={false}>
            <td>C</td>
            <td>D</td>
          </DataTableRow>
        </DataTableBody>
      </DataTable>,
    );

    const thead = screen.getByRole("columnheader", { name: "列一" }).closest("thead")!;
    expect(thead).toHaveClass(
      "sticky",
      "top-0",
      "bg-table-head",
      "[&>tr:last-child>th]:shadow-[inset_0_-1px_0_var(--border-soft)]",
    );

    const interactiveRow = screen.getByText("A").closest("tr")!;
    const staticRow = screen.getByText("C").closest("tr")!;
    expect(interactiveRow).toHaveClass("group/row", "hover:bg-overlay/[.02]");
    expect(staticRow).not.toHaveClass("group/row");
  });
});

describe("SortableHead", () => {
  it("正确渲染 aria-sort、触发点击、数值右对齐与激活/未激活图标", async () => {
    const user = userEvent.setup();
    const onSort = vi.fn();

    const { rerender } = render(
      <DataTable>
        <DataTableHeader>
          <tr>
            <SortableHead active={false} order="desc" onSort={onSort}>
              代码
            </SortableHead>
            <SortableHead active order="desc" numeric onSort={onSort}>
              金额
            </SortableHead>
          </tr>
        </DataTableHeader>
      </DataTable>,
    );

    const inactiveTh = screen.getByRole("columnheader", { name: "代码" });
    const activeTh = screen.getByRole("columnheader", { name: "金额" });

    expect(inactiveTh).toHaveAttribute("aria-sort", "none");
    expect(activeTh).toHaveAttribute("aria-sort", "descending");
    expect(activeTh.className).toContain("text-right");

    const inactiveBtn = screen.getByRole("button", { name: "代码" });
    const activeBtn = screen.getByRole("button", { name: "金额" });
    expect(inactiveBtn.querySelector("svg")).toHaveClass("lucide-arrow-up-down");
    expect(inactiveBtn.querySelector("svg")).toHaveClass("opacity-50");
    expect(inactiveBtn.className).toContain("text-faint");

    expect(activeBtn.querySelector("svg")).toHaveClass("lucide-arrow-down");
    expect(activeBtn.className).toContain("text-foreground");
    expect(activeBtn.className).toContain("flex-row-reverse");
    expect(activeBtn.className).toContain("ml-auto");

    await user.click(inactiveBtn);
    expect(onSort).toHaveBeenCalledTimes(1);

    rerender(
      <DataTable>
        <DataTableHeader>
          <tr>
            <SortableHead active order="asc" onSort={onSort}>
              代码
            </SortableHead>
          </tr>
        </DataTableHeader>
      </DataTable>,
    );

    const ascTh = screen.getByRole("columnheader", { name: "代码" });
    expect(ascTh).toHaveAttribute("aria-sort", "ascending");
    expect(screen.getByRole("button", { name: "代码" }).querySelector("svg")).toHaveClass(
      "lucide-arrow-up",
    );
  });
});

describe("SortOrderToggle", () => {
  it("渲染当前标签与无障碍说明，点击切换排序方向并支持 xs/sm 尺寸", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();

    const { rerender } = render(
      <SortOrderToggle order="desc" onChange={onChange} ascLabel="最早优先" descLabel="最新优先" size="xs" />,
    );

    const descBtn = screen.getByRole("button", { name: "当前最新优先，点击切换为最早优先" });
    expect(descBtn).toHaveTextContent("最新优先");
    expect(descBtn.className).toContain("h-6");
    expect(descBtn.querySelector("svg")).toHaveClass("lucide-arrow-down");

    await user.click(descBtn);
    expect(onChange).toHaveBeenCalledWith("asc");

    rerender(<SortOrderToggle order="asc" onChange={onChange} />);
    const ascBtn = screen.getByRole("button", { name: "当前升序，点击切换为降序" });
    expect(ascBtn).toHaveTextContent("升序");
    expect(ascBtn.className).toContain("h-7");
    expect(ascBtn.querySelector("svg")).toHaveClass("lucide-arrow-up");

    await user.click(ascBtn);
    expect(onChange).toHaveBeenCalledWith("desc");
  });
});
