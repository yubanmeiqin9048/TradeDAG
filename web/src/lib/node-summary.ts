/**
 * 节点一句话摘要：画布节点副标题、节点结果表与图编辑器共用，
 * 保证「运行」与「编辑图」两种模式下同一节点显示相同的文字。
 * 目录未读到时回退为插件/策略身份与缺失提示；未选择时如实写「未选…」，不把空值当成名称。
 */
import type {
  GraphNode,
  Pricing,
  StrategyGroup,
  TradeSizing as TradeSizingOutput,
  Unit,
  ValueSpecOutput,
  Watchlist,
} from "@/api/resources";
import { getNodeTemplates } from "@/lib/field-catalog";
import { shortId } from "@/lib/format";
import {
  SET_STAT_LABELS,
  type DraftNode,
  type NodeConfig,
  type TradeRule,
  type TradeSizing,
  type ValueSpec,
} from "@/lib/graph";
import {
  ENVIRONMENT_LABEL,
  ORDER_EVENT_KIND_SHORT,
  PRICING_MODE_LABEL,
  TRADE_ACTION_LABEL,
  WATCHLIST_OPERATION_LABEL,
  pricingOffsetLabel,
} from "@/lib/labels";
import { confirmationSummary } from "@/lib/route-rules";
import { formatSourceIdLabel, formatSourceRefLabel, type SourceRef } from "@/lib/source-catalog";

/** 摘要需要的目录：按插件分组的策略目录、交易单元名称与具名股票池。 */
export interface SummaryCatalog {
  strategies: StrategyGroup[];
  units: Unit[];
  watchlists?: Watchlist[];
}

export const SET_LABEL = {
  union: "并集",
  intersection: "交集",
  difference: "差集",
} as const;

export const SORT_LABEL = {
  single: "单项",
  lexicographic: "同值再比",
  weighted: "加权评分",
} as const;

/**
 * 策略显示名；支持来源节点 `(plugin_id, strategy_id)` 与成员 `source_ids` 复合标识。
 */
export function strategyLabel(ref: string | SourceRef, catalog: SummaryCatalog): string {
  if (typeof ref === "string") return formatSourceIdLabel(ref, catalog.strategies);
  return formatSourceRefLabel(ref, catalog.strategies);
}

/**
 * 交易单元显示名。
 */
export function unitLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.units.find((u) => u.unit_id === id)?.config.name ?? shortId(id, "U-");
}

/**
 * 股票池显示名。
 */
export function watchlistLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.watchlists?.find((w) => w.watchlist_id === id)?.name ?? shortId(id, "WL-");
}

/**
 * 带交易类型标注的单元名称，如「主仓（实盘）」「试验（模拟）」。
 */
export function unitLabelWithType(id: string, catalog: SummaryCatalog): string {
  const unit = catalog.units.find((u) => u.unit_id === id);
  if (!unit) return shortId(id, "U-");
  return `${unit.config.name}（${ENVIRONMENT_LABEL[unit.environment]}）`;
}

function countConditionLeaves(
  group: Extract<NodeConfig | GraphNode["config"], { kind: "route" }>["rules"][number]["condition"],
): { leaves: number; nested: boolean } {
  let leaves = 0;
  let nested = false;
  for (const item of group.items) {
    if (item.kind === "group") {
      nested = true;
      const sub = countConditionLeaves(item);
      leaves += sub.leaves;
    } else {
      leaves += 1;
    }
  }
  return { leaves, nested };
}

type AnyTradeRule = TradeRule | Extract<GraphNode["config"], { kind: "trade" }>["rule"];

function pricingShortLabel(p: TradeRule["pricing"] | Pricing): string {
  let base: string;
  if (p.mode === "counterparty") {
    base = `对手 ${p.rank ?? 1} 档`;
  } else if (p.mode === "same_side") {
    base = `同侧 ${p.rank ?? 1} 档`;
  } else if (p.mode === "bid" || p.mode === "ask") {
    base = `${PRICING_MODE_LABEL[p.mode].slice(0, 1)} ${p.rank ?? 1} 档`;
  } else if (p.mode === "fixed") {
    base = p.price ? `固定 ${p.price} 元` : "固定未填";
  } else if (p.mode === "field") {
    base = p.value?.kind === "field" ? `字段 ${p.value.field}` : PRICING_MODE_LABEL.field;
  } else if (p.mode === "formula") {
    base =
      p.value?.kind === "formula"
        ? `公式 ${p.value.output ?? p.value.use.formula_id}`
        : p.value?.kind === "expression"
          ? `表达式 ${p.value.text || "未填"}`
          : PRICING_MODE_LABEL.formula;
  } else {
    base = PRICING_MODE_LABEL[p.mode] ?? p.mode;
  }
  const offset = pricingOffsetLabel(p);
  const label = offset ? `${base} ${offset}` : base;
  return p.clamp_to_limits ? `${label} 截断` : label;
}

function formatPctRatio(ratio: number): string {
  const pct = Number((ratio * 100).toFixed(4));
  return `${pct}%`;
}

function shortValueSpecLabel(
  spec: ValueSpec | ValueSpecOutput | null | undefined,
  kind: "shares" | "yuan" | "percent",
): string {
  if (!spec) return "未填";
  if (spec.kind === "constant") {
    if (kind === "percent") return formatPctRatio(spec.value);
    if (kind === "yuan") return `${spec.value} 元`;
    return `${spec.value} 股`;
  }
  if (spec.kind === "field") return spec.field;
  if (spec.kind === "expression") return spec.text.trim() ? `表达式(${spec.text.trim().slice(0, 12)})` : "表达式";
  if (spec.kind === "set_stat") return SET_STAT_LABELS[spec.stat] ?? spec.stat;
  return spec.output ? `公式(${spec.output})` : "公式";
}

function tradeSizingSummaryParts(
  action: "buy" | "sell" | "rebalance",
  sizing: TradeSizing | TradeSizingOutput | undefined,
  maxBuyCount?: number | null,
): string[] {
  const parts: string[] = [];
  const mode = sizing?.mode;
  const val = sizing?.value ?? null;
  if (action === "buy") {
    if (mode === "fixed_amount") parts.push(`买入 ${shortValueSpecLabel(val, "yuan")}`);
    else if (mode === "available_cash_pct") parts.push(`可用资金 ${shortValueSpecLabel(val, "percent")}`);
    else if (mode === "total_assets_pct") parts.push(`总资产 ${shortValueSpecLabel(val, "percent")}`);
    else if (mode === "equal_batch") parts.push(`等额分配可用资金 ${shortValueSpecLabel(val, "percent")}`);
    else if (mode === "remaining_quota") parts.push("按剩余名额分配");
    else parts.push(`买 ${shortValueSpecLabel(val, "shares")}`);
    if (maxBuyCount != null) parts.push(`限买 ${maxBuyCount} 只`);
  } else if (action === "sell") {
    if (mode === "all") parts.push("全部卖出");
    else if (mode === "fixed_amount") parts.push(`卖出 ${shortValueSpecLabel(val, "yuan")}`);
    else if (mode === "position_pct") parts.push(`持仓 ${shortValueSpecLabel(val, "percent")}`);
    else if (mode === "sellable_pct") parts.push(`可卖 ${shortValueSpecLabel(val, "percent")}`);
    else parts.push(`卖 ${shortValueSpecLabel(val, "shares")}`);
  } else {
    if (mode === "target_value") parts.push(`目标市值 ${shortValueSpecLabel(val, "yuan")}`);
    else if (mode === "target_weight_pct") parts.push(`目标仓位 ${shortValueSpecLabel(val, "percent")}`);
    else if (mode === "equal_weight_batch") parts.push(`本批等权 ${shortValueSpecLabel(val, "percent")}`);
    else parts.push(`目标 ${shortValueSpecLabel(val, "shares")}`);
    if (sizing?.direction === "buy_only") parts.push("仅买入");
    else if (sizing?.direction === "sell_only") parts.push("仅卖出");
    if (sizing?.min_delta) {
      const unitKind =
        sizing.min_delta_unit === "shares" ? "shares" : sizing.min_delta_unit === "weight_pct" ? "percent" : "yuan";
      parts.push(`差额≥${shortValueSpecLabel(sizing.min_delta, unitKind)}`);
    }
  }
  return parts;
}

function tradeRuleSummaryParts(rule: AnyTradeRule): string[] {
  const parts: string[] = [
    pricingShortLabel(
      rule.pricing ?? {
        mode: "previous_close",
        rank: null,
        price: null,
        value: null,
        offset_mode: "none",
        offset_value: "0",
        clamp_to_limits: false,
      },
    ),
    rule.confirmation === "auto" ? "自动提交" : "人工确认",
  ];
  if ((rule.priority ?? 0) !== 0) parts.push(`优先级 ${rule.priority}`);
  if (rule.shortage_policy === "skip") parts.push("不足跳过");
  if (rule.opening_auction) parts.push("开盘竞价");
  if (rule.closing_auction) parts.push("收盘竞价");
  if (rule.pre_submit) parts.push("提前提交");
  return parts;
}

function scheduleShortLabel(
  schedule: Extract<NodeConfig | GraphNode["config"], { kind: "trigger" }>["schedule"],
  catalog?: SummaryCatalog,
): string {
  if (schedule.mode === "manual") return "手动触发";
  if (schedule.mode === "daily") {
    const first = schedule.times[0]?.slice(0, 5) ?? "";
    const extra = schedule.times.length > 1 ? ` 等 ${schedule.times.length} 个时刻` : "";
    return first ? `每日 ${first}${extra}` : "每日定时";
  }
  if (schedule.mode === "watchlist_event") {
    const wlName = schedule.watchlist_id
      ? catalog?.watchlists?.find((w) => w.watchlist_id === schedule.watchlist_id)?.name ?? shortId(schedule.watchlist_id)
      : "未选股票池";
    return `${wlName} ${schedule.change === "joined" ? "加入" : "移出"}`;
  }
  if (schedule.mode === "order_event") {
    const kind = ORDER_EVENT_KIND_SHORT[schedule.event_kind] ?? schedule.event_kind;
    const side = schedule.side === "buy" ? "买入" : schedule.side === "sell" ? "卖出" : "";
    return `委托${side}${kind}`;
  }
  const win = schedule.windows?.length ? `（${schedule.windows.length} 时段）` : "";
  return `每 ${schedule.seconds}s${win}`;
}

/**
 * 节点主标题：优先展示用户自定义名称，触发节点次之回退入口名称，最后回退节点类型名。
 */
export function nodeDisplayTitle(
  node: Pick<DraftNode | GraphNode, "name" | "config">,
  kindName: (kind: string) => string,
): string {
  const custom = (node.name ?? "").trim();
  if (custom) return custom;
  if (node.config.kind === "trigger" && node.config.name.trim()) {
    return node.config.name.trim();
  }
  if (node.config.kind === "trade") {
    return TRADE_ACTION_LABEL[node.config.action] ?? kindName(node.config.kind);
  }
  return kindName(node.config.kind);
}

/**
 * 节点摘要，接受已保存修订的节点配置或编辑中的草稿配置。
 * 自动反映关键参数以及非默认的折叠设置。
 */
export function nodeSummary(config: NodeConfig | GraphNode["config"], catalog: SummaryCatalog): string {
  const c = config;
  switch (c.kind) {
    case "trigger": {
      const parts = [scheduleShortLabel(c.schedule, catalog)];
      const defaults = getNodeTemplates().trigger_defaults;
      if (
        c.run_seconds !== defaults.run_seconds ||
        c.result_seconds !== defaults.result_seconds ||
        c.plan_seconds !== defaults.plan_seconds
      ) {
        parts.push(`期限 ${c.run_seconds}/${c.result_seconds}/${c.plan_seconds}s`);
      }
      return parts.join(" · ");
    }
    case "source":
      return strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog);
    case "watchlist":
      if (!c.watchlist_id.trim()) return "未选股票池";
      return watchlistLabel(c.watchlist_id, catalog);
    case "positions":
      if (!c.unit_ids.length) return "未选单元";
      return c.unit_ids.length <= 2
        ? `${c.unit_ids.map((id) => unitLabel(id, catalog)).join("、")} 持仓`
        : `${c.unit_ids.length} 个单元的持仓`;
    case "open_orders": {
      const ids = c.unit_ids ?? [];
      if (!ids.length) return "未选单元";
      const unitText =
        ids.length <= 2 ? ids.map((id) => unitLabel(id, catalog)).join("、") : `${ids.length} 个单元`;
      const parts = [unitText];
      if (c.side) parts.push(c.side === "buy" ? "仅买单" : "仅卖单");
      if (c.scope === "unit_managed") parts.push("单元内受管委托");
      return parts.join(" · ");
    }
    case "securities":
      if (!c.securities.length) return "未指定股票";
      return c.securities.length <= 2
        ? c.securities.map((s) => s.name || `${s.market}.${s.code}`).join("、")
        : `${c.securities.length} 只指定股票`;
    case "compute": {
      const names: string[] = [];
      for (const item of c.fields) {
        if (item.kind === "field") {
          if (item.name.trim()) names.push(item.name.trim());
        } else {
          const aliases = item.aliases ?? {};
          const outs = item.use.outputs.length
            ? item.use.outputs.map((o) => aliases[o]?.trim() || o)
            : ["信号"];
          names.push(...outs);
        }
      }
      if (!names.length) return "未配置计算项";
      const preview = names.length <= 2 ? names.join("、") : `${names.slice(0, 2).join("、")} 等`;
      return `计算 ${names.length} 项：${preview}`;
    }
    case "route": {
      const base =
        c.rules.length === 1
          ? (() => {
              const rule = c.rules[0]!;
              const { leaves, nested } = countConditionLeaves(rule.condition);
              return `${leaves} 个条件${nested ? "（含子组）" : ""} · ${rule.condition.combine === "all" ? "全部满足" : "任一满足"}`;
            })()
          : `${c.match_mode === "independent" ? "独立匹配" : "互斥匹配"} · ${c.rules.length} 路`;
      const extras: string[] = [];
      if ((c.unit_ids?.length ?? 0) > 0) {
        extras.push(`分单元(${c.unit_ids.length})`);
      }
      if (c.rules.length === 1) {
        const confText = confirmationSummary(c.rules[0]!);
        if (confText) extras.push(confText);
        if (c.show_other) extras.push("显其他");
      } else {
        if (c.rules.some((r) => confirmationSummary(r))) extras.push("含频控");
        if (!c.show_other) extras.push("隐其他");
      }
      if (c.show_incomputable) extras.push("显不可计算");
      return extras.length ? `${base} · ${extras.join(" · ")}` : base;
    }
    case "set":
      return SET_LABEL[c.operation] ?? c.operation;
    case "sort": {
      const base = `${SORT_LABEL[c.method]} · ${c.terms.length} 项`;
      return c.top_n != null ? `${base} · 前 ${c.top_n} 只` : base;
    }
    case "take":
      return `取前 ${c.count} 只`;
    case "watchlist_write": {
      const target = c.watchlist_id.trim() ? watchlistLabel(c.watchlist_id, catalog) : "未选股票池";
      const op = WATCHLIST_OPERATION_LABEL[c.operation];
      const extra: string[] = [];
      if (c.operation === "add" && c.update_existing) extra.push("更新已有快照");
      if (c.operation !== "remove" && (c.capture_fields?.length ?? 0) > 0) {
        extra.push(`捕获 ${c.capture_fields!.length} 字段`);
      }
      return extra.length ? `${op} → ${target} · ${extra.join(" · ")}` : `${op} → ${target}`;
    }
    case "trade": {
      const actionLabel = TRADE_ACTION_LABEL[c.action];
      const scope = c.unit_scope ?? "fixed";
      const ids = c.unit_ids ?? [];
      const target =
        scope === "inherit"
          ? "沿用输入归属"
          : !ids.length
            ? "未选单元"
            : ids.length <= 2
              ? ids.map((id) => unitLabel(id, catalog)).join("、")
              : `${ids.length} 个单元`;
      const sizingParts = tradeSizingSummaryParts(c.action, c.sizing, c.max_buy_count);
      return [`${actionLabel} · ${target}`, ...sizingParts, ...tradeRuleSummaryParts(c.rule ?? {})].join(" · ");
    }
    case "cancel": {
      const scope = c.unit_scope ?? "inherit";
      const ids = c.unit_ids ?? [];
      const target =
        scope === "inherit"
          ? "沿用输入归属"
          : !ids.length
            ? "未选单元"
            : ids.length <= 2
              ? ids.map((id) => unitLabel(id, catalog)).join("、")
              : `${ids.length} 个单元`;
      const parts = [`撤单 · ${target}`];
      if (c.side) parts.push(c.side === "buy" ? "仅买单" : "仅卖单");
      if (c.scope === "unit_managed") parts.push("单元内受管委托");
      return parts.join(" · ");
    }
  }
}

export interface NodeSummaryLines {
  primary: string;
  secondary?: string;
  unconfigured?: boolean;
}

/**
 * 节点卡片两行结构化摘要：让宽节点卡片在画布上无需点开即可一眼读懂关键参数。
 */
export function nodeSummaryLines(
  config: NodeConfig | GraphNode["config"],
  catalog: SummaryCatalog,
): NodeSummaryLines {
  const c = config;
  switch (c.kind) {
    case "trigger": {
      const primary = scheduleShortLabel(c.schedule, catalog);
      const defaults = getNodeTemplates().trigger_defaults;
      const customTimeout =
        c.run_seconds !== defaults.run_seconds ||
        c.result_seconds !== defaults.result_seconds ||
        c.plan_seconds !== defaults.plan_seconds;
      const secondary = customTimeout
        ? `轮次 ${c.run_seconds}s · 有效 ${c.result_seconds}s · 计划 ${c.plan_seconds}s`
        : c.schedule.mode === "interval" && c.schedule.windows?.length
          ? c.schedule.windows.map((w) => `${w.start.slice(0, 5)}-${w.end.slice(0, 5)}`).join(" / ")
          : undefined;
      return { primary, secondary, unconfigured: primary.includes("未选") };
    }
    case "source": {
      const label = strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog);
      const missing = !c.plugin_id.trim() || !c.strategy_id.trim();
      return {
        primary: missing ? "未选外部策略" : label,
        secondary: missing ? undefined : `来源 ${c.plugin_id}`,
        unconfigured: missing,
      };
    }
    case "watchlist": {
      const missing = !c.watchlist_id.trim();
      return {
        primary: missing ? "未选股票池" : watchlistLabel(c.watchlist_id, catalog),
        secondary: missing ? undefined : "读取当前成员及入池快照",
        unconfigured: missing,
      };
    }
    case "positions": {
      const missing = !c.unit_ids.length;
      const names = c.unit_ids.map((id) => unitLabelWithType(id, catalog));
      return {
        primary: missing ? "未选交易单元" : names.slice(0, 2).join("、") + (names.length > 2 ? ` 等 ${names.length} 个` : ""),
        secondary: missing ? undefined : "读取当前持仓集合",
        unconfigured: missing,
      };
    }
    case "open_orders": {
      const ids = c.unit_ids ?? [];
      const missing = !ids.length;
      const names = ids.map((id) => unitLabelWithType(id, catalog));
      const parts: string[] = [];
      if (c.side) parts.push(c.side === "buy" ? "仅买单" : "仅卖单");
      parts.push(c.scope === "unit_managed" ? "单元内受管委托" : "当前工作流委托");
      return {
        primary: missing ? "未选交易单元" : names.slice(0, 2).join("、") + (names.length > 2 ? ` 等 ${names.length} 个` : ""),
        secondary: missing ? undefined : parts.join(" · "),
        unconfigured: missing,
      };
    }
    case "securities": {
      const missing = !c.securities.length;
      return {
        primary: missing
          ? "未指定股票"
          : c.securities.slice(0, 2).map((s) => s.name || `${s.market}.${s.code}`).join("、") +
            (c.securities.length > 2 ? ` 等 ${c.securities.length} 只` : ""),
        secondary: missing ? undefined : `共 ${c.securities.length} 只固定标的`,
        unconfigured: missing,
      };
    }
    case "compute": {
      const names: string[] = [];
      for (const item of c.fields) {
        if (item.kind === "field") {
          if (item.name.trim()) names.push(item.name.trim());
        } else {
          const aliases = item.aliases ?? {};
          const outs = item.use.outputs.length
            ? item.use.outputs.map((o) => aliases[o]?.trim() || o)
            : ["信号"];
          names.push(...outs);
        }
      }
      if (!names.length) return { primary: "未配置计算字段", unconfigured: true };
      return {
        primary: names.slice(0, 3).join("、") + (names.length > 3 ? ` 等 ${names.length} 项` : ""),
        secondary: `新增 ${names.length} 个计算字段`,
      };
    }
    case "sort": {
      const missing = c.terms.length === 0;
      return {
        primary: `${SORT_LABEL[c.method]} · ${c.terms.length} 项依据`,
        secondary: c.top_n != null ? `仅保留前 ${c.top_n} 只` : "保留全部并附名次",
        unconfigured: missing,
      };
    }
    case "take":
      return {
        primary: `截取前 ${c.count} 只`,
        secondary: "按当前有序集合位置保留",
      };
    case "watchlist_write": {
      const missing = !c.watchlist_id.trim();
      const target = missing ? "未选股票池" : watchlistLabel(c.watchlist_id, catalog);
      const op = WATCHLIST_OPERATION_LABEL[c.operation];
      const extras: string[] = [];
      if (c.operation === "add" && c.update_existing) extras.push("更新快照");
      if (c.operation !== "remove" && (c.capture_fields?.length ?? 0) > 0) {
        extras.push(`捕获 ${c.capture_fields!.length} 字段`);
      }
      return {
        primary: `${op} → ${target}`,
        secondary: extras.length ? extras.join(" · ") : undefined,
        unconfigured: missing,
      };
    }
    case "trade": {
      const actionLabel = TRADE_ACTION_LABEL[c.action];
      const scope = c.unit_scope ?? "fixed";
      const ids = c.unit_ids ?? [];
      const missing = scope !== "inherit" && ids.length === 0;
      const target =
        scope === "inherit"
          ? "沿用输入归属"
          : missing
            ? "未选交易单元"
            : ids.slice(0, 2).map((id) => unitLabelWithType(id, catalog)).join("、") +
              (ids.length > 2 ? ` 等 ${ids.length} 个` : "");
      const sizing = tradeSizingSummaryParts(c.action, c.sizing, c.max_buy_count);
      const rules = tradeRuleSummaryParts(c.rule ?? {});
      return {
        primary: `${actionLabel} · ${sizing.join(" · ")}`,
        secondary: `${target} · ${rules.join(" · ")}`,
        unconfigured: missing,
      };
    }
    case "cancel": {
      const scope = c.unit_scope ?? "inherit";
      const ids = c.unit_ids ?? [];
      const missing = scope !== "inherit" && ids.length === 0;
      const target =
        scope === "inherit"
          ? "沿用输入归属"
          : missing
            ? "未选交易单元"
            : ids.slice(0, 2).map((id) => unitLabelWithType(id, catalog)).join("、") +
              (ids.length > 2 ? ` 等 ${ids.length} 个` : "");
      const extras: string[] = [];
      if (c.side) extras.push(c.side === "buy" ? "仅撤买单" : "仅撤卖单");
      extras.push(c.scope === "unit_managed" ? "单元内受管委托" : "当前工作流委托");
      return {
        primary: `撤单 · ${target}`,
        secondary: extras.join(" · "),
        unconfigured: missing,
      };
    }
    default:
      return { primary: nodeSummary(config, catalog) };
  }
}
