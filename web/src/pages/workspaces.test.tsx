import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import {
  api,
  type AccountSnapshot,
  type Definition,
  type EntryOverview,
  type FeeRule,
  type NodeType,
  type Order,
  type Revision,
  type ServiceStatus,
  type Unassigned,
  type Unit,
  type Workflow,
} from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { StatusProvider } from "@/hooks/use-status";
import { UnsavedGuardProvider } from "@/hooks/use-unsaved-guard";
import { activateRadixTab } from "@/test/radix";

import { DeskPage } from "./desk";
import { GraphEditor } from "./graph-editor";
import { LedgerPage } from "./ledger";
import { SystemPage } from "./system";

const NOW = "2026-12-08T01:20:00+00:00";
const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: NOW });

afterEach(() => {
  cleanup();
  toast.clear();
  window.location.hash = "";
  vi.restoreAllMocks();
});

it("今日盯盘：顶栏运行护栏支持原位连接终端、刷新账户，并在入口抽屉内经二次确认开启提交授权", async () => {
  let wf: Workflow = {
    workflow_id: "wf-auction",
    name: "竞价首板",
    revision_id: "rev-1",
    paused: false,
    authorized: false,
    archived: false,
  };
  let entry: EntryOverview = {
    entry_id: "entry-0925",
    name: "09:25 竞价入口",
    paused: false,
    authorized: false,
    schedule: { mode: "daily", at: "09:25:00" },
    next_scheduled_at: "2026-12-08T09:25:00+08:00",
    schedule_problem: null,
    current_run_id: null,
    latest_skip: null,
    skip_count: 0,
  };
  let services: ServiceStatus[] = [
    { service: "terminal", state: "limited", reason: "终端未连接", checked_at: NOW, plugin_state: "available" },
    { service: "reconciliation", state: "unknown", reason: "今日尚未核对", checked_at: null, plugin_state: null },
  ];

  vi.spyOn(api, "status").mockImplementation(async () => services);
  vi.spyOn(api, "pending").mockImplementation(async () => ({
    pending_plans: [],
    authorized_plans: [],
    invalid_plans: [],
    unknown_orders: [],
    evidence_orders: [],
    failed_runs: [],
    timed_out_runs: [],
    recent_runs: [],
    units: [],
    workflows: [wf],
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 0,
    tracking: 0,
    needs_evidence: 0,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "entries").mockImplementation(async () => page([entry]));

  const connectSpy = vi.spyOn(api, "connectTerminal").mockImplementation(async () => {
    services = services.map((s) =>
      s.service === "terminal" ? { ...s, state: "available", reason: null } : s,
    );
    return {
      plugin_id: "xiadan",
      plugin_name: "下单终端",
      plugin_version: "1.0.0",
      session_ready: true,
      state: "available",
      reason: "账户核验通过",
      checked_at: NOW,
      restart_required: false,
    };
  });

  const refreshSpy = vi.spyOn(api, "refreshAccount").mockImplementation(async () => {
    services = services.map((s) =>
      s.service === "reconciliation" ? { ...s, state: "available", reason: null, checked_at: NOW } : s,
    );
    return {
      complete: true,
      checked_at: NOW,
      covered_through: "2026-12-08",
      checks: {
        identity: { state: "verified", reason: null },
        activity: { state: "verified", reason: null },
        cash: { state: "verified", reason: null },
        holdings: { state: "verified", reason: null },
        freezes: { state: "verified", reason: null },
      },
      snapshot: null,
      cash_sync: null,
    };
  });

  const authSpy = vi.spyOn(api, "authorizeEntry").mockImplementation(async (_wid, _eid, authorized) => {
    entry = { ...entry, authorized };
    wf = { ...wf, authorized };
    return { entry_id: entry.entry_id, name: entry.name, paused: entry.paused, authorized };
  });

  render(
    <TooltipProvider>
      <StatusProvider>
        <DeskPage />
      </StatusProvider>
    </TooltipProvider>,
  );

  const guardrail = within(await screen.findByRole("region", { name: "盘前与运行就绪护栏" }));
  expect(await guardrail.findByText(/1 个调度中 · 0\/1 全开提交授权/)).toBeInTheDocument();

  // 1. 原位连接终端
  fireEvent.click(guardrail.getByRole("button", { name: "连接终端" }));
  await waitFor(() => expect(connectSpy).toHaveBeenCalledTimes(1));
  expect(await guardrail.findByText("已就绪")).toBeInTheDocument();

  // 2. 原位刷新账户基准
  fireEvent.click(guardrail.getByRole("button", { name: "刷新账户" }));
  await waitFor(() => expect(refreshSpy).toHaveBeenCalledTimes(1));
  expect(await guardrail.findByText("基准有效")).toBeInTheDocument();

  // 3. 打开入口与授权抽屉并开启提交授权
  fireEvent.click(guardrail.getByRole("button", { name: "入口与授权" }));
  const sheet = within(await screen.findByRole("dialog"));
  expect(await sheet.findByText("09:25 竞价入口")).toBeInTheDocument();
  fireEvent.click(sheet.getByRole("button", { name: "允许提交" }));

  const confirm = within(await screen.findByRole("alertdialog"));
  fireEvent.click(confirm.getByRole("button", { name: "确认开启提交授权" }));
  await waitFor(() => expect(authSpy).toHaveBeenCalledWith("wf-auction", "entry-0925", true));
  expect(await guardrail.findByText(/1 个调度中 · 已开授权/)).toBeInTheDocument();
});

it("资产与账本：在同一工作区内整合交易单元持仓、委托成交核对与一键创建盘后备份", async () => {
  const unit: Unit = {
    unit_id: "u-main",
    config: { name: "龙头主仓", max_holdings: 4, allocation: "equal_batch" },
    archived: false,
    cash: "80000.00",
    reserved_cash: "0.00",
    occupied_holding_quota: 1,
    blockers: [],
  };
  const snapshot: AccountSnapshot = {
    account_snapshot_id: "snap-1",
    received_at: NOW,
    available_cash: "100000.00",
    frozen_cash: "0.00",
    holdings: [],
    resource_revision: 1,
    order_freezes: [],
  };
  const unassigned: Unassigned = {
    account_snapshot_id: "snap-1",
    snapshot_received_at: NOW,
    cash: "20000.00",
    holdings: [],
    differences: [],
  };
  const order: Order = {
    order_id: "ord-need-ev",
    plan_id: "plan-1",
    external_order_id: "00668",
    send_state: "possibly_sent",
    acceptance: "unknown",
    termination: "unknown",
    cancel_state: "none",
    filled_shares: 0,
    filled_amount: "0",
    calculated_fee: "0",
    reconciliation: "needs_evidence",
  };

  vi.spyOn(api, "units").mockResolvedValue(page([unit]));
  vi.spyOn(api, "account").mockResolvedValue(snapshot);
  vi.spyOn(api, "unassigned").mockResolvedValue(unassigned);
  vi.spyOn(api, "accountReconciliation").mockResolvedValue(null);
  vi.spyOn(api, "accountResources").mockResolvedValue({
    baseline: null,
    available_cash: "100000.00",
    holdings: [],
    issues: [],
    cash_sync: null,
  });
  vi.spyOn(api, "positions").mockResolvedValue(page([]));
  vi.spyOn(api, "lots").mockResolvedValue(page([]));
  vi.spyOn(api, "reservations").mockResolvedValue(page([]));
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 1,
    tracking: 0,
    needs_evidence: 1,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "orders").mockResolvedValue(page([order]));
  vi.spyOn(api, "order").mockResolvedValue(order);
  vi.spyOn(api, "fills").mockResolvedValue(page([]));
  vi.spyOn(api, "evidence").mockResolvedValue(page([]));
  vi.spyOn(api, "plan").mockResolvedValue({
    plan_id: "plan-1",
    batch_id: "b-1",
    intent_ids: ["i-1"],
    main_node_id: "n-buy",
    position: { unit_id: "u-main", security: { market: "SH", code: "600519" } },
    side: "buy",
    limit_price: "100.00",
    shares: 100,
    estimated_fee: "5.00",
    fee_rule: { commission_rate: "0.00025", minimum_commission: "5", transfer_fee_rate: "0", stamp_tax_rate: "0" },
    rule: {
      priority: 1,
      pricing: { mode: "fixed", price: "100.00", rank: null, offset_pct: "0" },
      confirmation: "manual",
      opening_auction: false,
      closing_auction: false,
      pre_submit: false,
    },
    input_ids: [],
    generated_at: NOW,
    deadline: NOW,
    status: "submitted",
    reason: null,
  });
  const backupSpy = vi.spyOn(api, "createBackup").mockResolvedValue({
    backup_id: "bkp-20261208",
    store_id: "store-1",
    format: "trading.workbench.backup/1",
  });

  render(
    <TooltipProvider>
      <LedgerPage />
    </TooltipProvider>,
  );

  expect((await screen.findAllByText("龙头主仓")).length).toBeGreaterThan(0);
  // 工具条展示待补证据徽标，无需离开页面即可切换到委托与成交核对
  const ordersBtn = await screen.findByRole("button", { name: /委托与成交核对.*1 待补证据/ });
  fireEvent.click(ordersBtn);
  expect(await screen.findByText("#00668")).toBeInTheDocument();

  // 一键创建盘后快照备份
  fireEvent.click(screen.getByRole("button", { name: "创建盘后备份" }));
  await waitFor(() => expect(backupSpy).toHaveBeenCalledTimes(1));
});

it("策略工作室：图编辑器内筛选节点支持滑出抽屉原位新建公式并自动回填到节点", async () => {
  const wf: Workflow = {
    workflow_id: "wf-1",
    name: "趋势突破",
    revision_id: "rev-1",
    paused: false,
    authorized: false,
    archived: false,
  };
  const revision: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [],
      edges: [],
    },
  };
  const nodeTypes: NodeType[] = [{ kind: "filter", name: "条件筛选", input_types: ["candidates"] }];

  let savedFormulas: Definition[] = [];
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "formulas").mockImplementation(async () => page(savedFormulas));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([wf]));
  const saveFormulaSpy = vi.spyOn(api, "saveFormula").mockImplementation(async (def: Definition) => {
    savedFormulas = [def, ...savedFormulas.filter((x) => x.formula_id !== def.formula_id)];
    return {
      definition: def,
      affected_entries: [],
    };
  });

  render(
    <TooltipProvider>
      <UnsavedGuardProvider>
        <GraphEditor wf={wf} revision={revision} nodeTypes={nodeTypes} onSaved={() => {}} onClose={() => {}} />
      </UnsavedGuardProvider>
    </TooltipProvider>,
  );

  // 从左侧节点面板添加筛选节点，自动打开右侧属性检查器
  const palette = within(await screen.findByRole("navigation", { name: "节点面板" }));
  fireEvent.click(palette.getByRole("button", { name: /条件筛选/ }));
  const inspector = within(await screen.findByRole("complementary", { name: "检查器" }));

  // 点击「+新建公式」打开原位侧抽屉，不离开图编辑器
  fireEvent.click(inspector.getByRole("button", { name: "+新建公式" }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(drawer.getByText("原位新建公式因子")).toBeInTheDocument();

  fireEvent.change(drawer.getByRole("textbox", { name: "公式名称" }), {
    target: { value: "放量突破信号" },
  });
  fireEvent.click(drawer.getByRole("button", { name: "保存公式" }));
  await waitFor(() => expect(saveFormulaSpy).toHaveBeenCalledTimes(1));

  // 保存后节点立即自动回填该新建公式与默认输出
  expect((await inspector.findAllByText(/放量突破信号/)).length).toBeGreaterThan(0);
});

it("系统与规则：统一收拢插件与接入、A 股交易费用与数据备份三项低频设置", async () => {
  const fee: FeeRule = {
    commission_rate: "0.0002",
    minimum_commission: "5",
    transfer_fee_rate: "0.00001",
    stamp_tax_rate: "0.0005",
  };
  vi.spyOn(api, "listPlugins").mockResolvedValue({
    plugins: [],
    capabilities: [],
    restart_required: false,
    directory_error: null,
  });
  vi.spyOn(api, "status").mockResolvedValue([]);
  const feeSpy = vi.spyOn(api, "feeRule").mockResolvedValue(fee);

  render(
    <TooltipProvider>
      <UnsavedGuardProvider>
        <SystemPage />
      </UnsavedGuardProvider>
    </TooltipProvider>,
  );

  expect(screen.getByRole("tab", { name: /插件与接入/ })).toHaveAttribute("aria-selected", "true");
  expect(feeSpy).not.toHaveBeenCalled();

  activateRadixTab(screen.getByRole("tab", { name: /A 股交易费用/ }));
  await waitFor(() => expect(feeSpy).toHaveBeenCalledTimes(1));
  expect(await screen.findByDisplayValue("0.0002")).toBeInTheDocument();
});
