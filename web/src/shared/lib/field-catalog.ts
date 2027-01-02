import { useSyncExternalStore } from "react";

import { queryKeys } from "@/shared/api/queries";
import { api, type FieldCatalog, type NodeTemplatesCatalog, type NodeType } from "@/shared/api/resources";
import { workbenchQueryOptions } from "./query";

const EMPTY_FIELD_CATALOG: FieldCatalog = {
  fields: {
    market: [],
    source: [],
    advice: [],
    watchlist: [],
    unit: [],
    position: [],
    trade: [],
    open_order_summary: [],
    open_order_detail: [],
    sort: [],
    event: [],
  },
  language: {
    history: [],
    current_symbols: [],
    fact_symbols: [],
    position: [],
    event_fields: [],
    dynainfo_codes: [],
    finance_codes: [],
    arity: {},
    variadic_min_arity: {},
    text_functions: [],
    series_functions: [],
    functions: [],
    fields: [],
    keywords: [],
    snippets: [],
  },
  change_topics: [],
  security_rules: {
    sh_stock_prefixes: [],
    sz_stock_prefixes: [],
    sh_etf_prefixes: [],
    sh_etf_suffix: "0",
    sz_etf_prefixes: [],
    sh_index_prefixes: [],
    sz_index_prefixes: [],
    reference_indices: [],
  },
  trade_rules: {
    buy_sizing_modes: [],
    sell_sizing_modes: [],
    rebalance_sizing_modes: [],
    book_pricing_modes: [],
    route_reserved_port_ids: [],
    route_reserved_rule_names: [],
  },
  node_types: [],
  node_templates: {
    default_inputs: { period: "day", adjustment: "none", include_in_progress: false, window: null },
    default_recursive_window: 120,
    default_confirmation: { mode: "immediate", count: 1, seconds: 0 },
    trigger_defaults: { run_seconds: 300, result_seconds: 60, plan_seconds: 60 },
    schedules: {} as NodeTemplatesCatalog["schedules"],
    trade_sizings: {} as NodeTemplatesCatalog["trade_sizings"],
    action_default_sizings: {} as NodeTemplatesCatalog["action_default_sizings"],
    pricings: {} as NodeTemplatesCatalog["pricings"],
    action_default_pricings: {} as NodeTemplatesCatalog["action_default_pricings"],
    set_ports: {} as NodeTemplatesCatalog["set_ports"],
    trigger_ports: {} as NodeTemplatesCatalog["trigger_ports"],
    route_fixed_ports: [],
  },
};

function readVitestPreloadedCatalog(): FieldCatalog | null {
  const raw = typeof process !== "undefined" ? process.env?.__TRADEDAG_FIELD_CATALOG__ : undefined;
  if (!raw) return null;
  return JSON.parse(raw) as FieldCatalog;
}

const preloaded = readVitestPreloadedCatalog();
let currentCatalog: FieldCatalog = preloaded ?? EMPTY_FIELD_CATALOG;
let catalogLoaded = preloaded !== null;
const listeners = new Set<() => void>();

let cachedLabelCatalog: FieldCatalog | null = null;
let cachedLabelMap: Record<string, string> = {};

function notify(): void {
  for (const listener of listeners) listener();
}

export function getFieldCatalog(): FieldCatalog {
  return currentCatalog;
}

export function isFieldCatalogLoaded(): boolean {
  return catalogLoaded;
}

export function setFieldCatalog(catalog: FieldCatalog): void {
  currentCatalog = catalog;
  catalogLoaded = true;
  notify();
}

export function subscribeFieldCatalog(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useFieldCatalog(): FieldCatalog {
  return useSyncExternalStore(subscribeFieldCatalog, getFieldCatalog, getFieldCatalog);
}

async function fetchAndSyncFieldCatalog(signal: AbortSignal): Promise<FieldCatalog> {
  const catalog = await api.fieldCatalog(signal);
  setFieldCatalog(catalog);
  return catalog;
}

export function syncFieldCatalogQueryOptions() {
  return workbenchQueryOptions<FieldCatalog>({
    queryKey: queryKeys.fieldCatalog,
    queryFn: fetchAndSyncFieldCatalog,
    staleTime: Infinity,
    gcTime: Infinity,
    ...(preloaded ? { initialData: preloaded } : {}),
  });
}

export function getFieldLabelMap(): Record<string, string> {
  if (cachedLabelCatalog !== currentCatalog) {
    cachedLabelCatalog = currentCatalog;
    cachedLabelMap = Object.fromEntries(
      Object.values(currentCatalog.fields)
        .flat()
        .map((spec) => [`${spec.namespace}:${spec.field}`, spec.label]),
    );
  }
  return cachedLabelMap;
}

export function fieldLabel(namespace: string, field: string): string | undefined {
  return getFieldLabelMap()[`${namespace}:${field}`];
}

export function getChangeTopics(): readonly FieldCatalog["change_topics"][number][] {
  return getFieldCatalog().change_topics;
}

export function getSecurityRules(): FieldCatalog["security_rules"] {
  return getFieldCatalog().security_rules;
}

export function getTradeRules(): FieldCatalog["trade_rules"] {
  return getFieldCatalog().trade_rules;
}

export function getNodeTypes(): readonly NodeType[] {
  return getFieldCatalog().node_types;
}

export function getNodeTemplates(): NodeTemplatesCatalog {
  return getFieldCatalog().node_templates;
}
