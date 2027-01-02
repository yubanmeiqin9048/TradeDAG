import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type NodeResult, type Revision, type Run, type Watchlist, type WatchlistDetail } from "@/shared/api/resources";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { LiveProvider } from "@/shared/hooks/use-live";
import { fakeEventSource } from "@/test/event-source";
import { renderWithRouter } from "@/test/router";

import { WatchlistsPage } from "./watchlists-page";
import { RunDetail } from "@/features/workflow-list/workflows-page";

const WL_DAILY: Watchlist = {
  watchlist_id: "wl-daily",
  name: "当日早盘池",
  lifetime: "trading_day",
  created_at: "2026-11-20T09:30:00+08:00",
  updated_at: "2026-11-20T09:35:00+08:00",
  member_count: 2,
  trading_date: "2026-11-20",
};

const WL_PERM: Watchlist = {
  watchlist_id: "wl-perm",
  name: "核心观察池",
  lifetime: "permanent",
  created_at: "2026-11-19T09:30:00+08:00",
  updated_at: "2026-11-20T09:35:00+08:00",
  member_count: 0,
  trading_date: null,
};

const DAILY_DETAIL: WatchlistDetail = {
  ...WL_DAILY,
  members: [
    {
      security: { market: "SH", code: "600519", name: "贵州茅台" },
      entered_at: "2026-11-20T09:35:00+08:00",
      entry_price: "100.50",
      entry_price_problem: null,
      entry_quote_at: "2026-11-20T09:35:00+08:00",
      source_ids: ["niulai/s1"],
      entry_rank: 1,
      entry_score: 98.5,
      snapshot_fields: [
        {
          name: "early_strength",
          value: 88.2,
          unit: "number",
          computed_at: "2026-11-20T09:35:00+08:00",
          problem: null,
          source_node_id: "cmp",
          source_node_name: "早盘计算",
        },
      ],
      updated_at: "2026-11-20T09:35:00+08:00",
    },
    {
      security: { market: "SZ", code: "000001", name: "平安银行" },
      entered_at: "2026-11-20T09:35:00+08:00",
      entry_price: null,
      entry_price_problem: {
        code: "missing_input",
        message: "入池时缺少有效最新价",
      },
      entry_quote_at: null,
      source_ids: ["niulai/s1"],
      entry_rank: 2,
      entry_score: 72.0,
      snapshot_fields: [],
      updated_at: "2026-11-20T09:35:00+08:00",
    },
  ],
};

function renderPage() {
  return renderWithRouter(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <WatchlistsPage />
      </LiveProvider>
    </TooltipProvider>,
  );
}

describe("WatchlistsPage", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders watchlist snapshots, missing-quote markers, and supports manual add/remove and creation", async () => {
    vi.spyOn(api, "watchlists").mockResolvedValue([WL_DAILY, WL_PERM]);
    vi.spyOn(api, "watchlist").mockImplementation(async (id) =>
      id === "wl-daily" ? DAILY_DETAIL : { ...WL_PERM, members: [] },
    );
    const addSpy = vi.spyOn(api, "addWatchlistMembers").mockResolvedValue({
      watchlist: DAILY_DETAIL,
      diff: {
        watchlist_id: "wl-daily",
        watchlist_name: "当日早盘池",
        lifetime: "trading_day",
        trading_date: "2026-11-20",
        operation: "add",
        occurred_at: "2026-11-20T09:40:00+08:00",
        joined: [DAILY_DETAIL.members[0]!],
        removed: [],
        updated: [],
        unchanged: [],
        skipped: [],
      },
    });
    const removeSpy = vi.spyOn(api, "removeWatchlistMembers").mockResolvedValue({
      watchlist: { ...DAILY_DETAIL, member_count: 1, members: [DAILY_DETAIL.members[1]!] },
      diff: {
        watchlist_id: "wl-daily",
        watchlist_name: "当日早盘池",
        lifetime: "trading_day",
        trading_date: "2026-11-20",
        operation: "remove",
        occurred_at: "2026-11-20T09:41:00+08:00",
        joined: [],
        removed: [DAILY_DETAIL.members[0]!],
        updated: [],
        unchanged: [],
        skipped: [],
      },
    });
    const createSpy = vi.spyOn(api, "createWatchlist").mockResolvedValue({
      watchlist_id: "wl-new",
      name: "尾盘备选池",
      lifetime: "permanent",
      created_at: "2026-11-20T14:50:00+08:00",
      updated_at: "2026-11-20T14:50:00+08:00",
      member_count: 0,
      trading_date: null,
    });

    renderPage();

    expect(await screen.findByText("贵州茅台")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "证券" })).toHaveClass("sticky", "left-0", "z-20", "bg-table-head");
    expect(screen.getByText(/early_strength: 88.2/)).toBeInTheDocument();
    expect(screen.getByText(/有 1 只成员入池时缺少有效报价/)).toBeInTheDocument();
    expect(screen.getByText("入池时缺少有效最新价")).toBeInTheDocument();

    expect(screen.queryByLabelText("股票代码")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "添加成员" }));
    fireEvent.change(await screen.findByLabelText("股票代码"), { target: { value: "600036" } });
    const addSubmit = screen.getByRole("button", { name: "添加" });
    expect(addSubmit).toHaveClass("bg-primary");
    fireEvent.click(addSubmit);
    await waitFor(() =>
      expect(addSpy).toHaveBeenCalledWith("wl-daily", {
        securities: [{ market: "SH", code: "600036" }],
        update_existing: false,
      }),
    );
    await waitFor(() => expect(screen.queryByLabelText("股票代码")).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "移除 600519" }));
    await waitFor(() =>
      expect(removeSpy).toHaveBeenCalledWith("wl-daily", {
        securities: [{ market: "SH", code: "600519" }],
      }),
    );

    fireEvent.click(screen.getByRole("button", { name: "新建股票池" }));
    fireEvent.change(await screen.findByLabelText("股票池名称"), { target: { value: "尾盘备选池" } });
    fireEvent.click(screen.getByRole("button", { name: /长期有效/ }));
    const createSubmit = screen.getByRole("button", { name: "创建" });
    expect(createSubmit).toHaveClass("bg-primary");
    fireEvent.click(createSubmit);
    await waitFor(() =>
      expect(createSpy).toHaveBeenCalledWith({
        name: "尾盘备选池",
        lifetime: "permanent",
      }),
    );
  });

  it("displays watchlist replace failure reason in RunDetail when membership is unknown", async () => {
    const run: Run = {
      run_id: "run-wl-fail",
      workflow_id: "wf-1",
      revision_id: "rev-1",
      entry_id: "t1",
      node_ids: ["wr"],
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
      trigger_id: "trig-wl-1",
      scheduled_at: null,
      started_at: "2026-11-20T09:35:00+08:00",
      deadline: "2026-11-20T09:40:00+08:00",
      ended_at: "2026-11-20T09:35:02+08:00",
      status: "failed",
      chain_path: [],
      details_pruned: false,
    };
    const graph: Revision["graph"] = {
      nodes: [
        {
          node_id: "t1",
          x: 0,
          y: 0,
          enabled: true,
          name: "",
          config: { kind: "trigger", name: "手动", schedule: { mode: "manual" }, run_seconds: 300, result_seconds: 60, plan_seconds: 60 },
        },
        {
          node_id: "wr",
          x: 240,
          y: 0,
          enabled: true,
          name: "",
          config: { kind: "watchlist_write", watchlist_id: "wl-daily", operation: "replace", update_existing: false, capture_fields: [] },
        },
      ],
      edges: [],
    };
    const writeResult: NodeResult = {
      result_id: "res-wr",
      run_id: "run-wl-fail",
      node_id: "wr",
      status: "failed",
      total: 0,
      skipped_total: 1,
      input_total: 2,
      deadline: "2026-11-20T09:40:00+08:00",
      deadline_reason: null,
      inputs: [],
      snapshot_ids: [],
      problem: {
        code: "insufficient_evidence",
        message: "存在 1 只归属未知股票，本次覆盖失败并保留原股票池",
        node_id: "wr",
      },
      submission_problem: null,
      ports: [],
      watchlist_diff: null,
      set_stats: [],
      position_limit_actions: [],
    };

    vi.spyOn(api, "runResults").mockResolvedValue({ items: [writeResult], total: 1, refreshed_at: "2026-11-20T09:35:02+08:00" });
    vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-11-20T09:35:02+08:00" });
    vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-11-20T09:35:02+08:00" });
    vi.spyOn(api, "portMembers").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-11-20T09:35:02+08:00" });

    renderWithRouter(
      <TooltipProvider>
        <LiveProvider source={fakeEventSource}>
          <RunDetail
            run={run}
            graph={graph}
            kindName={(k) => (k === "watchlist_write" ? "写入股票池" : k)}
            catalog={{ strategies: [], units: [], watchlists: [WL_DAILY] }}
            currentRevisionId="rev-1"
            onClearRun={() => {}}
          />
        </LiveProvider>
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "节点总览" }));
    expect(await screen.findByText("存在 1 只归属未知股票，本次覆盖失败并保留原股票池")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看写入股票池成员" }));
    const failureBox = await screen.findByTestId("watchlist-write-failure");
    expect(failureBox).toHaveTextContent("存在 1 只归属未知股票，本次覆盖失败并保留原股票池");
  });

  it("supports adding mixed ordinary stocks and exchange-traded ETFs and rejects SH primary-market codes", async () => {
    vi.spyOn(api, "watchlists").mockResolvedValue([WL_DAILY]);
    vi.spyOn(api, "watchlist").mockResolvedValue(DAILY_DETAIL);
    const addSpy = vi.spyOn(api, "addWatchlistMembers").mockResolvedValue({
      watchlist: DAILY_DETAIL,
      diff: {
        watchlist_id: "wl-daily",
        watchlist_name: "当日早盘池",
        lifetime: "trading_day",
        trading_date: "2026-11-20",
        operation: "add",
        occurred_at: "2026-11-20T09:42:00+08:00",
        joined: [],
        removed: [],
        updated: [],
        unchanged: [],
        skipped: [],
      },
    });

    renderPage();
    expect(await screen.findByText("贵州茅台")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "添加成员" }));
    const input = await screen.findByLabelText("股票代码");
    fireEvent.change(input, { target: { value: "510301" } });
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    expect(await screen.findByText(/不是受支持的沪深普通 A 股或场内 ETF/)).toBeInTheDocument();
    expect(addSpy).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "600036, 510300, 159915, 158001" } });
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() =>
      expect(addSpy).toHaveBeenCalledWith("wl-daily", {
        securities: [
          { market: "SH", code: "600036" },
          { market: "SH", code: "510300" },
          { market: "SZ", code: "159915" },
          { market: "SZ", code: "158001" },
        ],
        update_existing: false,
      }),
    );
  });

  it("formats ETF watchlist entry_price with fixed 3 decimals and ordinary stocks with 2 decimals", async () => {
    vi.spyOn(api, "watchlists").mockResolvedValue([WL_DAILY]);
    vi.spyOn(api, "watchlist").mockResolvedValue({
      ...DAILY_DETAIL,
      members: [
        {
          ...DAILY_DETAIL.members[0],
          security: { market: "SH", code: "510300", name: "沪深300ETF" },
          entry_price: "1.23",
        },
        {
          ...DAILY_DETAIL.members[0],
          security: { market: "SZ", code: "159915", name: "创业板ETF" },
          entry_price: "2.3450",
        },
        {
          ...DAILY_DETAIL.members[0],
          security: { market: "SZ", code: "000001", name: "平安银行" },
          entry_price: "12.300",
        },
      ],
    });

    renderPage();

    expect(await screen.findByText("1.230")).toBeInTheDocument();
    expect(screen.getByText("2.345")).toBeInTheDocument();
    expect(screen.getByText("12.30")).toBeInTheDocument();
    expect(screen.queryByText("12.300")).not.toBeInTheDocument();
  });

  it("paginates watchlist members client-side with page-size switching and jump-to-page", async () => {
    const user = userEvent.setup();
    const members = Array.from({ length: 55 }, (_, i) => ({
      ...DAILY_DETAIL.members[0]!,
      security: {
        market: "SH" as const,
        code: String(600001 + i),
        name: `样本股${String(i + 1).padStart(2, "0")}`,
      },
    }));
    vi.spyOn(api, "watchlists").mockResolvedValue([{ ...WL_DAILY, member_count: 55 }]);
    vi.spyOn(api, "watchlist").mockResolvedValue({
      ...DAILY_DETAIL,
      member_count: 55,
      members,
    });

    renderPage();

    expect(await screen.findByText("样本股01")).toBeInTheDocument();
    expect(screen.getByText("样本股50")).toBeInTheDocument();
    expect(screen.queryByText("样本股51")).not.toBeInTheDocument();

    const jump = screen.getByLabelText("跳转页码");
    fireEvent.change(jump, { target: { value: "2" } });
    fireEvent.keyDown(jump, { key: "Enter" });
    expect(await screen.findByText("样本股51")).toBeInTheDocument();
    expect(screen.getByText("样本股55")).toBeInTheDocument();
    expect(screen.queryByText("样本股01")).not.toBeInTheDocument();

    await user.click(screen.getByRole("combobox", { name: "每页条数" }));
    await user.click(await screen.findByRole("option", { name: "20 条/页" }));
    expect(await screen.findByText("样本股01")).toBeInTheDocument();
    expect(screen.getByText("样本股20")).toBeInTheDocument();
    expect(screen.queryByText("样本股21")).not.toBeInTheDocument();

    const jumpBack = screen.getByLabelText("跳转页码");
    fireEvent.change(jumpBack, { target: { value: "2" } });
    fireEvent.keyDown(jumpBack, { key: "Enter" });
    expect(await screen.findByText("样本股21")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "证券" }));
    expect(screen.getByRole("columnheader", { name: "证券" })).toHaveAttribute("aria-sort", "descending");
    expect(await screen.findByText("样本股55")).toBeInTheDocument();
    expect(screen.queryByText("样本股21")).not.toBeInTheDocument();
  });

  it("sorts watchlist members client-side while keeping null values last in both directions", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "watchlists").mockResolvedValue([{ ...WL_DAILY, member_count: 3 }]);
    vi.spyOn(api, "watchlist").mockResolvedValue({
      ...DAILY_DETAIL,
      member_count: 3,
      members: [
        {
          ...DAILY_DETAIL.members[0]!,
          security: { market: "SH", code: "600519", name: "贵州茅台" },
          entered_at: "2026-11-20T09:35:00+08:00",
          entry_price: "100.50",
          entry_rank: 2,
        },
        {
          ...DAILY_DETAIL.members[1]!,
          security: { market: "SZ", code: "000001", name: "平安银行" },
          entered_at: "2026-11-20T09:30:00+08:00",
          entry_price: null,
          entry_rank: null,
        },
        {
          ...DAILY_DETAIL.members[0]!,
          security: { market: "SH", code: "600036", name: "招商银行" },
          entered_at: "2026-11-20T09:40:00+08:00",
          entry_price: "35.20",
          entry_rank: 1,
        },
      ],
    });

    renderPage();
    expect(await screen.findByText("贵州茅台")).toBeInTheDocument();

    const rowNames = () =>
      within(screen.getByRole("table"))
        .getAllByRole("row")
        .slice(1)
        .map((r) => r.textContent ?? "");

    expect(screen.getByRole("columnheader", { name: "证券" })).toHaveAttribute("aria-sort", "ascending");
    expect(rowNames().map((t) => t.slice(0, 4))).toEqual(["招商银行", "贵州茅台", "平安银行"]);

    const priceHeader = screen.getByRole("columnheader", { name: "入池价格 / 行情时点" });
    await user.click(within(priceHeader).getByRole("button", { name: "入池价格 / 行情时点" }));
    expect(priceHeader).toHaveAttribute("aria-sort", "descending");
    expect(rowNames().map((t) => t.slice(0, 4))).toEqual(["贵州茅台", "招商银行", "平安银行"]);

    await user.click(within(priceHeader).getByRole("button", { name: "入池价格 / 行情时点" }));
    expect(priceHeader).toHaveAttribute("aria-sort", "ascending");
    expect(rowNames().map((t) => t.slice(0, 4))).toEqual(["招商银行", "贵州茅台", "平安银行"]);

    const rankHeader = screen.getByRole("columnheader", { name: "来源 / 名次 / 评分" });
    await user.click(within(rankHeader).getByRole("button", { name: "来源 / 名次 / 评分" }));
    expect(rankHeader).toHaveAttribute("aria-sort", "ascending");
    expect(rowNames().map((t) => t.slice(0, 4))).toEqual(["招商银行", "贵州茅台", "平安银行"]);
  });

  it("renders compact top switcher under 900px without duplicate h1 and switches watchlists via Base UI Select", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "watchlists").mockResolvedValue([WL_DAILY, WL_PERM]);
    vi.spyOn(api, "watchlist").mockImplementation(async (id) =>
      id === "wl-daily" ? DAILY_DETAIL : { ...WL_PERM, members: [] },
    );

    const originalMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query.includes("899px"),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    try {
      renderPage();

      expect(await screen.findByText("贵州茅台")).toBeInTheDocument();
      expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: /全部股票池/ })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "新建股票池" })).toBeInTheDocument();

      await user.click(screen.getByRole("combobox", { name: "切换股票池" }));
      await user.click(await screen.findByRole("option", { name: /核心观察池/ }));
      expect(await screen.findByRole("heading", { name: "核心观察池" })).toBeInTheDocument();
      expect(screen.getByText("当前无有效成员")).toBeInTheDocument();
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });
});
