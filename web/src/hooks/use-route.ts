/**
 * 全站统一类型化 Hash 路由：
 * - 6 个一级工作区：pending / workflows / formulas / units / execution / plugins
 * - 完整解析各页面的二级切页与资源深链，消除页面私有 hashchange 监听与解析漂移
 * - 兼容旧版 `#/system` 书签与深链，自动落到「插件与系统」的数据备份切页
 */
import { useEffect, useState } from "react";

export const ROUTES = ["pending", "workflows", "formulas", "units", "execution", "plugins"] as const;
export type Route = (typeof ROUTES)[number];
export type PluginsTab = "plugins" | "backups";
export type UnitsTab = "units" | "unassigned" | "fee-rule";

export interface ParsedRoute {
  route: Route;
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
}

function decodeSegment(raw: string | undefined): string | undefined {
  if (!raw) return undefined;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

export function parseRoute(hash: string): ParsedRoute {
  const parts = hash
    .replace(/^#\/?/, "")
    .split("/")
    .filter((segment) => segment.length > 0);
  const [head, s1, s2, s3] = parts;

  const base: ParsedRoute = {
    route: "pending",
    workflowEdit: false,
    unitsTab: "units",
    pluginsTab: "plugins",
  };

  if (head === "system") {
    return { ...base, route: "plugins", pluginsTab: "backups" };
  }

  const route: Route = (ROUTES as readonly string[]).includes(head ?? "") ? (head as Route) : "pending";

  switch (route) {
    case "pending":
      return {
        ...base,
        route,
        planId: s1 === "plans" ? decodeSegment(s2) : undefined,
      };
    case "workflows": {
      const workflowId = decodeSegment(s1);
      return {
        ...base,
        route,
        workflowId,
        runId: workflowId && s2 === "runs" ? decodeSegment(s3) : undefined,
        workflowEdit: Boolean(workflowId && s2 === "edit"),
      };
    }
    case "formulas":
      return {
        ...base,
        route,
        formulaId: decodeSegment(s1),
      };
    case "units": {
      if (s1 === "unassigned") {
        return { ...base, route, unitsTab: "unassigned" };
      }
      if (s1 === "fee-rule") {
        return { ...base, route, unitsTab: "fee-rule" };
      }
      return {
        ...base,
        route,
        unitsTab: "units",
        unitId: decodeSegment(s1),
      };
    }
    case "execution":
      return {
        ...base,
        route,
        orderId: s1 === "orders" ? decodeSegment(s2) : undefined,
      };
    case "plugins": {
      if (s1 === "backups") {
        return { ...base, route, pluginsTab: "backups" };
      }
      const pluginId = s1 === "items" ? decodeSegment(s2) : decodeSegment(s1);
      return {
        ...base,
        route,
        pluginsTab: "plugins",
        pluginId,
      };
    }
  }
}

export function navigateHash(nextHash: string) {
  const normalized = nextHash.startsWith("#") ? nextHash : `#/${nextHash.replace(/^\/+/, "")}`;
  if (window.location.hash !== normalized) {
    window.location.hash = normalized;
  }
}

/** 基于 hash 的响应式路由：静态托管无需服务端回退，刷新后精确恢复子视图与深链资源。 */
export function useRoute(): ParsedRoute {
  const [parsed, setParsed] = useState<ParsedRoute>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onChange = () => setParsed(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return parsed;
}
