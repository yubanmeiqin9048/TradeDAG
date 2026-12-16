/**
 * 全站统一类型化 Hash 路由（任务导向 3 工作区 + 底部设置）：
 * - 盘中执行（desk）：pending（含计划深链）
 * - 策略编排（strategy）：workflows / formulas
 * - 账户账本（ledger）：units（交易单元、未分配资产、交易费率） / execution（原单与核对） / fills（成交记录）
 * - 设置（settings）：plugins（插件与终端、数据备份）
 * 完整保留所有旧版 Hash 深链（含 `#/system`、`#/plugins/fee-rule`），并支持 query 参数筛选（unit_id/cycle_id/order_id/env）。
 */
import { useSyncExternalStore } from "react";

import type { EnvironmentFilter } from "@/hooks/use-environment-filter";
import { navigationSnapshot, subscribeNavigation } from "@/lib/navigation";
export { navigateHash } from "@/lib/navigation";

export const ROUTES = ["pending", "workflows", "formulas", "units", "execution", "fills", "plugins"] as const;
export type Route = (typeof ROUTES)[number];
export type WorkspaceId = "desk" | "strategy" | "ledger" | "settings";
export type PluginsTab = "plugins" | "backups";
export type UnitsTab = "units" | "unassigned" | "fee-rule";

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
}

export function workspaceOf(route: Route): WorkspaceId {
  switch (route) {
    case "pending":
      return "desk";
    case "workflows":
    case "formulas":
      return "strategy";
    case "units":
    case "execution":
    case "fills":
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

export function parseRoute(hash: string): ParsedRoute {
  const cleaned = hash.replace(/^#\/?/, "");
  const qIndex = cleaned.indexOf("?");
  const pathPart = qIndex >= 0 ? cleaned.slice(0, qIndex) : cleaned;
  const queryPart = qIndex >= 0 ? cleaned.slice(qIndex + 1) : "";
  const params = new URLSearchParams(queryPart);

  const parts = pathPart.split("/").filter((segment) => segment.length > 0);
  const [head, s1, s2, s3] = parts;

  const base: ParsedRoute = {
    route: "pending",
    workspace: "desk",
    workflowEdit: false,
    unitsTab: "units",
    pluginsTab: "plugins",
    filterUnitId: params.get("unit_id") || undefined,
    filterCycleId: params.get("cycle_id") || undefined,
    filterOrderId: params.get("order_id") || undefined,
    filterEnv: parseEnvParam(params.get("env") ?? params.get("environment")),
  };

  if (head === "system" || head === "settings") {
    if (s1 === "fee-rule") {
      return { ...base, route: "units", workspace: "ledger", unitsTab: "fee-rule" };
    }
    const tab: PluginsTab = head === "system" || s1 === "backups" ? "backups" : "plugins";
    return { ...base, route: "plugins", workspace: "settings", pluginsTab: tab };
  }

  const route: Route = (ROUTES as readonly string[]).includes(head ?? "") ? (head as Route) : "pending";
  const workspace = workspaceOf(route);

  switch (route) {
    case "pending":
      return {
        ...base,
        route,
        workspace,
        planId: s1 === "plans" ? decodeSegment(s2) : undefined,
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
