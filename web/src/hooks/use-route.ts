/**
 * 全站统一类型化 Hash 路由（用户使用场景导向四工作区）：
 * - 4 个一级工作区：
 *   1. `desk`（今日盯盘：盘前就绪护栏 + 待我处理 / 在途委托 / 今日轮次）
 *   2. `ledger`（资产与账本：账户总览 + 交易单元与持仓 / 委托与成交核对 / 待归属与差异核对）
 *   3. `studio`（策略工作室：工作流画布 / 公式库）
 *   4. `system`（系统与规则：插件与接入 / A 股交易费用 / 数据备份）
 * - 无缝兼容全部旧版能力导向深链（`#/pending`、`#/workflows`、`#/formulas`、`#/units`、`#/execution`、`#/plugins`），
 *   旧收藏与历史链接自动解析到新工作区对应子视图。
 */
import { useSyncExternalStore } from "react";

import { navigationSnapshot, subscribeNavigation } from "@/lib/navigation";
export { navigateHash } from "@/lib/navigation";

export const ROUTES = ["desk", "ledger", "studio", "settings"] as const;
export type Route = (typeof ROUTES)[number];

export type DeskTab = "queue" | "orders" | "runs";
export type LedgerTab = "units" | "orders" | "unassigned";
export type StudioTab = "workflows" | "formulas";
export type SystemTab = "plugins" | "fee-rule" | "backups";

/** 兼容旧子页面属性类型。 */
export type UnitsTab = "units" | "unassigned" | "fee-rule";
export type PluginsTab = "plugins" | "backups";

export interface ParsedRoute {
  route: Route;
  deskTab: DeskTab;
  ledgerTab: LedgerTab;
  studioTab: StudioTab;
  systemTab: SystemTab;
  planId?: string;
  workflowId?: string;
  runId?: string;
  workflowEdit: boolean;
  formulaId?: string;
  unitId?: string;
  orderId?: string;
  pluginId?: string;
}

function decodeSegment(raw: string | undefined): string | undefined {
  if (!raw) return undefined;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

const enc = encodeURIComponent;

export const routeHref = {
  desk: (tab: DeskTab = "queue") => (tab === "queue" ? "#/desk" : `#/desk/${tab}`),
  deskPlan: (planId: string) => `#/desk/plans/${enc(planId)}`,
  deskOrder: (orderId?: string) => (orderId ? `#/desk/orders/${enc(orderId)}` : "#/desk/orders"),
  deskRun: (runId?: string) => (runId ? `#/desk/runs/${enc(runId)}` : "#/desk/runs"),

  ledger: (tab: LedgerTab = "units") => (tab === "units" ? "#/ledger" : `#/ledger/${tab}`),
  ledgerUnit: (unitId?: string) => (unitId ? `#/ledger/units/${enc(unitId)}` : "#/ledger"),
  ledgerOrder: (orderId?: string) => (orderId ? `#/ledger/orders/${enc(orderId)}` : "#/ledger/orders"),
  ledgerUnassigned: () => "#/ledger/unassigned",

  studio: (tab: StudioTab = "workflows") => (tab === "workflows" ? "#/studio/workflows" : "#/studio/formulas"),
  workflow: (workflowId?: string, opts?: { runId?: string; edit?: boolean }) => {
    if (!workflowId) return "#/studio/workflows";
    const tail = opts?.edit ? "/edit" : opts?.runId ? `/runs/${enc(opts.runId)}` : "";
    return `#/studio/workflows/${enc(workflowId)}${tail}`;
  },
  formula: (formulaId?: string) => (formulaId ? `#/studio/formulas/${enc(formulaId)}` : "#/studio/formulas"),

  system: (tab: SystemTab = "plugins") => (tab === "plugins" ? "#/settings/plugins" : `#/settings/${tab}`),
  plugin: (pluginId?: string) => (pluginId ? `#/settings/plugins/${enc(pluginId)}` : "#/settings/plugins"),
  feeRule: () => "#/settings/fee-rule",
  backups: () => "#/settings/backups",
} as const;

export function parseRoute(hash: string): ParsedRoute {
  const parts = hash
    .replace(/^#\/?/, "")
    .split("/")
    .filter((segment) => segment.length > 0);
  const [head, s1, s2, s3, s4] = parts;

  const base: ParsedRoute = {
    route: "desk",
    deskTab: "queue",
    ledgerTab: "units",
    studioTab: "workflows",
    systemTab: "plugins",
    workflowEdit: false,
  };

  switch (head) {
    /* ---------- 1. 今日盯盘（含旧版 #/pending 兼容） ---------- */
    case undefined:
    case "desk": {
      if (s1 === "orders") {
        return { ...base, route: "desk", deskTab: "orders", orderId: decodeSegment(s2) };
      }
      if (s1 === "runs") {
        return { ...base, route: "desk", deskTab: "runs", runId: decodeSegment(s2) };
      }
      return {
        ...base,
        route: "desk",
        deskTab: "queue",
        planId: s1 === "plans" ? decodeSegment(s2) : undefined,
      };
    }
    case "pending":
      return {
        ...base,
        route: "desk",
        deskTab: "queue",
        planId: s1 === "plans" ? decodeSegment(s2) : undefined,
      };

    /* ---------- 2. 资产与账本（含旧版 #/units、#/execution 兼容） ---------- */
    case "ledger": {
      if (s1 === "unassigned") {
        return { ...base, route: "ledger", ledgerTab: "unassigned" };
      }
      if (s1 === "orders") {
        return { ...base, route: "ledger", ledgerTab: "orders", orderId: decodeSegment(s2) };
      }
      if (s1 === "units") {
        return { ...base, route: "ledger", ledgerTab: "units", unitId: decodeSegment(s2) };
      }
      return { ...base, route: "ledger", ledgerTab: "units", unitId: decodeSegment(s1) };
    }
    case "units": {
      if (s1 === "unassigned") {
        return { ...base, route: "ledger", ledgerTab: "unassigned" };
      }
      if (s1 === "fee-rule") {
        return { ...base, route: "settings", systemTab: "fee-rule" };
      }
      return {
        ...base,
        route: "ledger",
        ledgerTab: "units",
        unitId: decodeSegment(s1),
      };
    }
    case "execution":
      return {
        ...base,
        route: "ledger",
        ledgerTab: "orders",
        orderId: s1 === "orders" ? decodeSegment(s2) : decodeSegment(s1),
      };

    /* ---------- 3. 策略工作室（含旧版 #/workflows、#/formulas 兼容） ---------- */
    case "studio": {
      if (s1 === "formulas") {
        return {
          ...base,
          route: "studio",
          studioTab: "formulas",
          formulaId: decodeSegment(s2),
        };
      }
      if (s1 === "workflows" || !s1) {
        const workflowId = s1 === "workflows" ? decodeSegment(s2) : undefined;
        return {
          ...base,
          route: "studio",
          studioTab: "workflows",
          workflowId,
          runId: workflowId && s3 === "runs" ? decodeSegment(s4) : undefined,
          workflowEdit: Boolean(workflowId && s3 === "edit"),
        };
      }
      const workflowId = decodeSegment(s1);
      return {
        ...base,
        route: "studio",
        studioTab: "workflows",
        workflowId,
        runId: workflowId && s2 === "runs" ? decodeSegment(s3) : undefined,
        workflowEdit: Boolean(workflowId && s2 === "edit"),
      };
    }
    case "workflows": {
      const workflowId = decodeSegment(s1);
      return {
        ...base,
        route: "studio",
        studioTab: "workflows",
        workflowId,
        runId: workflowId && s2 === "runs" ? decodeSegment(s3) : undefined,
        workflowEdit: Boolean(workflowId && s2 === "edit"),
      };
    }
    case "formulas":
      return {
        ...base,
        route: "studio",
        studioTab: "formulas",
        formulaId: decodeSegment(s1),
      };

    /* ---------- 4. 系统与规则（含旧版 #/plugins、#/system 兼容） ---------- */
    case "settings": {
      if (s1 === "fee-rule") {
        return { ...base, route: "settings", systemTab: "fee-rule" };
      }
      if (s1 === "backups") {
        return { ...base, route: "settings", systemTab: "backups" };
      }
      const pluginId = s1 === "plugins" ? (s2 === "items" ? decodeSegment(s3) : decodeSegment(s2)) : decodeSegment(s1);
      return {
        ...base,
        route: "settings",
        systemTab: "plugins",
        pluginId,
      };
    }
    case "system": {
      if (!s1 || s1 === "backups") {
        return { ...base, route: "settings", systemTab: "backups" };
      }
      if (s1 === "fee-rule") {
        return { ...base, route: "settings", systemTab: "fee-rule" };
      }
      const pluginId = s1 === "plugins" ? (s2 === "items" ? decodeSegment(s3) : decodeSegment(s2)) : decodeSegment(s1);
      return {
        ...base,
        route: "settings",
        systemTab: "plugins",
        pluginId,
      };
    }
    case "plugins": {
      if (s1 === "backups") {
        return { ...base, route: "settings", systemTab: "backups" };
      }
      const pluginId = s1 === "items" ? decodeSegment(s2) : decodeSegment(s1);
      return {
        ...base,
        route: "settings",
        systemTab: "plugins",
        pluginId,
      };
    }

    default:
      return base;
  }
}

/** 基于 hash 的响应式路由：静态托管无需服务端回退，刷新后精确恢复子视图与深链资源。 */
export function useRoute(): ParsedRoute {
  return parseRoute(useSyncExternalStore(subscribeNavigation, navigationSnapshot));
}
