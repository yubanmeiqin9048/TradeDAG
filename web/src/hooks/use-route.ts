/**
 * 全站统一类型化 Hash 路由（分组扁平 6+1 一级导航，拆解过载工作区）：
 * - 执行组：总览（overview：`#/`）、盘中执行（desk：`#/pending`）、委托与成交（orders：`#/execution` | `#/fills`）
 * - 策略组：工作流（workflows：`#/workflows`）、公式库（formulas：`#/formulas`）
 * - 资产组：账户账本（ledger：`#/units`、`#/units/unassigned`、`#/units/fee-rule`）
 * - 底部设置：设置（settings：`#/plugins`、`#/plugins/backups`）
 * 完整保留所有旧版 Hash 深链（含 `#/system`、`#/plugins/fee-rule`），并支持 query 参数筛选（unit_id/cycle_id/order_id/env/filter/open/status）。
 */
import { useSyncExternalStore } from "react";

import type { EnvironmentFilter } from "@/hooks/use-environment-filter";
import { navigationSnapshot, subscribeNavigation } from "@/lib/navigation";
import { parseFrom } from "@/lib/return-link";
export { navigateHash } from "@/lib/navigation";

export const ROUTES = ["overview", "pending", "workflows", "formulas", "units", "execution", "fills", "plugins"] as const;
export type Route = (typeof ROUTES)[number];
export type WorkspaceId = "overview" | "desk" | "orders" | "workflows" | "formulas" | "ledger" | "settings";
export type PluginsTab = "plugins" | "backups";
export type UnitsTab = "units" | "unassigned" | "fee-rule";
export type PendingFilterParam = "all" | "pending" | "authorized" | "attention" | "unknown" | "evidence" | "run" | "invalid";
export type ExecutionFilterParam = "all" | "open" | "needs_evidence" | "tracking" | "reconciled";
export type WorkflowStatusParam = "running";

export interface ParsedRoute {
  route: Route;
  workspace: WorkspaceId;
  planId?: string;
  workflowId?: string;
  runId?: string;
  workflowEdit: boolean;
  formulaId?: string;
  unitsTab: UnitsTab;
  unitId?: string;
  orderId?: string;
  pluginsTab: PluginsTab;
  pluginId?: string;
  filterUnitId?: string;
  filterCycleId?: string;
  filterOrderId?: string;
  filterEnv?: EnvironmentFilter;
  pendingFilter?: PendingFilterParam;
  executionFilter?: ExecutionFilterParam;
  workflowStatus?: WorkflowStatusParam;
  /** 盘中执行当前选中项：计划、原单或失败轮次，对应 `#/pending/{plans|orders|runs}/{id}`。 */
  pendingItem?: { segment: "plans" | "orders" | "runs"; id: string };
  /** 跨页跳转时的来源深链，目标页据此显示返回条。 */
  from?: string;
}

export function workspaceOf(route: Route): WorkspaceId {
  switch (route) {
    case "overview":
      return "overview";
    case "pending":
      return "desk";
    case "execution":
    case "fills":
      return "orders";
    case "workflows":
      return "workflows";
    case "formulas":
      return "formulas";
    case "units":
      return "ledger";
    case "plugins":
      return "settings";
  }
}

function decodeSegment(raw: string | undefined): string | undefined {
  if (!raw) return undefined;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

function parseEnvParam(raw: string | null): EnvironmentFilter | undefined {
  if (raw === "all" || raw === "live" || raw === "simulated") return raw;
  return undefined;
}

function parsePendingFilter(raw: string | null): PendingFilterParam | undefined {
  if (
    raw === "all" ||
    raw === "pending" ||
    raw === "authorized" ||
    raw === "attention" ||
    raw === "unknown" ||
    raw === "evidence" ||
    raw === "run" ||
    raw === "invalid"
  ) {
    return raw;
  }
  return undefined;
}

function parseExecutionFilter(params: URLSearchParams): ExecutionFilterParam | undefined {
  if (params.get("open") === "true" || params.get("open") === "1") return "open";
  const raw = params.get("filter") ?? params.get("reconciliation");
  if (raw === "all" || raw === "open" || raw === "needs_evidence" || raw === "tracking" || raw === "reconciled") {
    return raw;
  }
  return undefined;
}

function parseWorkflowStatus(raw: string | null): WorkflowStatusParam | undefined {
  return raw === "running" ? "running" : undefined;
}

export function parseRoute(hash: string): ParsedRoute {
  const cleaned = hash.replace(/^#\/?/, "");
  const qIndex = cleaned.indexOf("?");
  const pathPart = qIndex >= 0 ? cleaned.slice(0, qIndex) : cleaned;
  const queryPart = qIndex >= 0 ? cleaned.slice(qIndex + 1) : "";
  const params = new URLSearchParams(queryPart);

  const parts = pathPart.split("/").filter((segment) => segment.length > 0);
  const [head, s1, s2, s3] = parts;

  const base: ParsedRoute = {
    route: "overview",
    workspace: "overview",
    workflowEdit: false,
    unitsTab: "units",
    pluginsTab: "plugins",
    filterUnitId: params.get("unit_id") || undefined,
    filterCycleId: params.get("cycle_id") || undefined,
    filterOrderId: params.get("order_id") || undefined,
    filterEnv: parseEnvParam(params.get("env") ?? params.get("environment")),
    from: parseFrom(params.get("from")),
  };

  if (head === "system" || head === "settings") {
    if (s1 === "fee-rule") {
      return { ...base, route: "units", workspace: "ledger", unitsTab: "fee-rule" };
    }
    const tab: PluginsTab = head === "system" || s1 === "backups" ? "backups" : "plugins";
    return { ...base, route: "plugins", workspace: "settings", pluginsTab: tab };
  }

  const route: Route = (ROUTES as readonly string[]).includes(head ?? "") ? (head as Route) : "overview";
  const workspace = workspaceOf(route);

  switch (route) {
    case "overview":
      return {
        ...base,
        route,
        workspace,
      };
    case "pending":
      return {
        ...base,
        route,
        workspace,
        planId: s1 === "plans" ? decodeSegment(s2) : undefined,
        pendingItem:
          (s1 === "plans" || s1 === "orders" || s1 === "runs") && decodeSegment(s2)
            ? { segment: s1, id: decodeSegment(s2) as string }
            : undefined,
        pendingFilter: parsePendingFilter(params.get("filter")),
      };
    case "workflows": {
      const workflowId = decodeSegment(s1);
      return {
        ...base,
        route,
        workspace,
        workflowId,
        runId: workflowId && s2 === "runs" ? decodeSegment(s3) : undefined,
        workflowEdit: Boolean(workflowId && s2 === "edit"),
        workflowStatus: parseWorkflowStatus(params.get("status")),
      };
    }
    case "formulas":
      return {
        ...base,
        route,
        workspace,
        formulaId: decodeSegment(s1),
      };
    case "units": {
      if (s1 === "unassigned") {
        return { ...base, route, workspace, unitsTab: "unassigned" };
      }
      if (s1 === "fee-rule") {
        return { ...base, route, workspace, unitsTab: "fee-rule" };
      }
      return {
        ...base,
        route,
        workspace,
        unitsTab: "units",
        unitId: decodeSegment(s1),
      };
    }
    case "execution":
      return {
        ...base,
        route,
        workspace,
        orderId: s1 === "orders" ? decodeSegment(s2) : undefined,
        executionFilter: parseExecutionFilter(params),
      };
    case "fills":
      return {
        ...base,
        route,
        workspace,
      };
    case "plugins": {
      if (s1 === "backups") {
        return { ...base, route, workspace, pluginsTab: "backups" };
      }
      if (s1 === "fee-rule") {
        return { ...base, route: "units", workspace: "ledger", unitsTab: "fee-rule" };
      }
      const pluginId = s1 === "items" ? decodeSegment(s2) : decodeSegment(s1);
      return {
        ...base,
        route,
        workspace,
        pluginsTab: "plugins",
        pluginId,
      };
    }
  }
}

/** 基于 hash 的响应式路由：静态托管无需服务端回退，刷新后精确恢复子视图与深链资源。 */
export function useRoute(): ParsedRoute {
  return parseRoute(useSyncExternalStore(subscribeNavigation, navigationSnapshot));
}
