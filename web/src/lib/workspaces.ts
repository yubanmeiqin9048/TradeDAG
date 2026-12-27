export const workspaces = {
  overview: "overview",
  execution: "orders",
  fills: "orders",
  plans: "orders",
  workflows: "workflows",
  watchlists: "watchlists",
  formulas: "formulas",
  backtests: "backtests",
  units: "ledger",
  plugins: "settings",
} as const;

export type Route = keyof typeof workspaces;
export type WorkspaceId = (typeof workspaces)[Route];
export type UnitsTab = "units" | "unassigned" | "fee-rule";
export type PluginsTab = "plugins" | "backups";

export const tabs = {
  orders: [
    { id: "execution", label: "原单与核对", to: "/execution" },
    { id: "fills", label: "成交记录", to: "/fills" },
    { id: "plans", label: "交易计划", to: "/plans" },
  ],
  ledger: [
    { id: "units", label: "交易单元", to: "/units" },
    { id: "unassigned", label: "未分配资产", to: "/units/unassigned" },
    { id: "fee-rule", label: "交易费率", to: "/units/fee-rule" },
  ],
  settings: [
    { id: "plugins", label: "插件管理", to: "/plugins" },
    { id: "backups", label: "数据备份", to: "/plugins/backups" },
  ],
} as const;

export type PagePath = "/" | `/${Exclude<Route, "overview">}` | (typeof tabs)[keyof typeof tabs][number]["to"];
