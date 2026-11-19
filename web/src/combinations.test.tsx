import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { CombinationConfiguration, PoolConfiguration, PoolDetail } from "./api";
import {
  CombinationSelect,
  combinationReady,
  operationKey,
  selectCombination,
  useCombinationDetail,
  type CombinationDetail,
} from "./combinations";
import { pool } from "./test-fixtures";
import { jsonResponse } from "./test-mock";

function configuration(combinations: CombinationConfiguration[] | null | undefined): PoolConfiguration {
  return {
    ...structuredClone(pool.configuration),
    combinations,
  };
}

const alpha: CombinationConfiguration = {
  combination_id: "alpha",
  source: "auction_long",
  polling_enabled: true,
  polling_start: "09:20",
  polling_end: "09:35",
  polling_interval_seconds: 30,
  selection_plan: "configured",
};

const beta: CombinationConfiguration = {
  ...alpha,
  combination_id: "beta",
  source: "morning_star",
  polling_enabled: false,
};

function detail(archived = false): CombinationDetail {
  return {
    detail: archived ? { ...structuredClone(pool), archived: true } : structuredClone(pool),
    loading: false,
    error: "",
    archived,
    refresh: async () => null,
  };
}

describe("selectCombination", () => {
  it("空值与空数组不冒充显式组合", () => {
    expect(selectCombination(configuration(null), "alpha").mode).toBe("legacy");
    expect(selectCombination(configuration(undefined), "alpha").mode).toBe("legacy");
    const none = selectCombination(configuration([]), "alpha");
    expect(none.mode).toBe("none");
    expect(none.selected).toBeNull();
    expect(none.options).toEqual([]);
  });

  it("有效查询优先，否则退回首个组合", () => {
    const selected = selectCombination(configuration([alpha, beta]), "beta");
    expect(selected.mode).toBe("explicit");
    expect(selected.selected?.combination_id).toBe("beta");
    expect(selectCombination(configuration([alpha, beta]), "missing").selected?.combination_id).toBe("alpha");
    expect(selectCombination(configuration([alpha, beta]), null).selected?.combination_id).toBe("alpha");
  });

  it("仅历史深链允许保留已移除组合", () => {
    const fallback = selectCombination(configuration([alpha, beta]), "retired");
    expect(fallback.removed).toBe(false);
    expect(fallback.selected?.combination_id).toBe("alpha");

    const removed = selectCombination(configuration([alpha, beta]), "retired", { allowRemoved: true });
    expect(removed.mode).toBe("explicit");
    expect(removed.removed).toBe(true);
    expect(removed.selected?.combination_id).toBe("retired");
    expect(removed.options.map((item) => item.combination_id)).toEqual(["alpha", "beta"]);

    expect(selectCombination(configuration([]), "retired", { allowRemoved: true }).removed).toBe(true);
  });
});

describe("operationKey", () => {
  it("以 JSON 数组无歧义区分股池与组合", () => {
    expect(operationKey("pool-1", null)).toBe(JSON.stringify(["pool-1", null]));
    expect(operationKey("pool-1", "alpha")).toBe(JSON.stringify(["pool-1", "alpha"]));
    expect(operationKey("a", "b")).not.toBe(operationKey("a-combination-b", null));
  });

  it("合法标识中的连字符不会与拼接分隔符碰撞", () => {
    expect(operationKey("a-b", "c")).not.toBe(operationKey("a", "b-c"));
    expect(operationKey("pool-1", "a-b")).not.toBe(operationKey("pool-1-a", "b"));
  });
});

describe("useCombinationDetail", () => {
  it("两个股池使用相同组合标识时丢弃旧池的延迟响应", async () => {
    const pending = new Map<string, (response: Response) => void>();
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (input: RequestInfo | URL) =>
          new Promise<Response>((resolve) => {
            pending.set(typeof input === "string" ? input : String(input), resolve);
          }),
      ),
    );
    const selection = selectCombination(configuration([alpha]), "alpha");
    const first: PoolDetail = { ...structuredClone(pool), pool_id: "pool-a", combination_id: "alpha" };
    const second: PoolDetail = { ...structuredClone(pool), pool_id: "pool-b", combination_id: "alpha" };
    const { result, rerender } = renderHook(
      ({ current }: { current: PoolDetail }) => useCombinationDetail(current, selection),
      { initialProps: { current: first } },
    );

    expect(pending.has("/api/pools/pool-a/combinations/alpha")).toBe(true);
    rerender({ current: second });
    expect(pending.has("/api/pools/pool-b/combinations/alpha")).toBe(true);

    await act(async () => {
      pending.get("/api/pools/pool-b/combinations/alpha")?.(jsonResponse(second));
    });
    await waitFor(() => expect(result.current.detail?.pool_id).toBe("pool-b"));

    await act(async () => {
      pending.get("/api/pools/pool-a/combinations/alpha")?.(jsonResponse(first));
    });
    expect(result.current.detail?.pool_id).toBe("pool-b");
    expect(result.current.error).toBe("");
    expect(result.current.loading).toBe(false);
  });
});

describe("combinationReady", () => {
  const selection = selectCombination(configuration([alpha, beta]), "alpha");
  const legacy = selectCombination(configuration(null), null);

  it("显式组合需详情可用且未归档", () => {
    expect(combinationReady(selection, detail())).toBe(true);
    expect(combinationReady(selection, { ...detail(), loading: true, detail: null })).toBe(false);
    expect(combinationReady(selection, { ...detail(), error: "读取失败" })).toBe(false);
    expect(combinationReady(selection, detail(true))).toBe(false);
  });

  it("显式空数组不可运行，旧单组合保留父详情", () => {
    expect(combinationReady(selectCombination(configuration([]), null), detail())).toBe(false);
    expect(combinationReady(legacy, detail())).toBe(true);
    expect(
      combinationReady(selectCombination(configuration([alpha]), "retired", { allowRemoved: true }), detail()),
    ).toBe(false);
  });
});

describe("CombinationSelect", () => {
  it("选择停用自动轮询的组合仍可手动运行", () => {
    const onChange = vi.fn();
    const selection = selectCombination(configuration([alpha, beta]), "alpha");
    render(
      <CombinationSelect
        onChange={onChange}
        selection={selection}
        sources={[
          { key: "auction_long", name: "竞价长龙" },
          { key: "morning_star", name: "早盘之星" },
        ]}
      />,
    );

    const select = screen.getByLabelText("轮询组合");
    expect(select).toHaveValue("alpha");
    expect(screen.getByText(/beta · 早盘之星 · 停用自动轮询/)).toBeInTheDocument();
    fireEvent.change(select, { target: { value: "beta" } });
    expect(onChange).toHaveBeenCalledWith("beta");
  });

  it("旧单组合不渲染选择器", () => {
    const { container } = render(
      <CombinationSelect onChange={() => undefined} selection={selectCombination(configuration(null), null)} sources={[]} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("已移除组合作为只读选中项展示", () => {
    render(
      <CombinationSelect
        onChange={() => undefined}
        selection={selectCombination(configuration([alpha]), "retired", { allowRemoved: true })}
        sources={[{ key: "auction_long", name: "竞价长龙" }]}
      />,
    );
    expect(screen.getByLabelText("轮询组合")).toHaveValue("retired");
    expect(screen.getByText("retired · 已移除")).toBeInTheDocument();
  });
});
