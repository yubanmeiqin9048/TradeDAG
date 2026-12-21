import { useSyncExternalStore } from "react";

import { api, type FieldCatalog } from "@/api/resources";

const EMPTY_FIELD_CATALOG: FieldCatalog = {
  fields: {
    market: [],
    source: [],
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
  },
  change_topics: [],
  security_rules: {
    sh_stock_prefixes: [],
    sz_stock_prefixes: [],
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
  builtin_formula_prefix: "builtin-",
};

function readVitestPreloadedCatalog(): FieldCatalog | null {
  const raw = typeof process !== "undefined" ? process.env?.__TRADEDAG_FIELD_CATALOG__ : undefined;
  if (!raw) return null;
  return JSON.parse(raw) as FieldCatalog;
}

const preloaded = readVitestPreloadedCatalog();
let currentCatalog: FieldCatalog = preloaded ?? EMPTY_FIELD_CATALOG;
let hydrated = preloaded !== null;
let inflight: Promise<FieldCatalog> | null = null;
const listeners = new Set<() => void>();

let cachedLabelCatalog: FieldCatalog | null = null;
let cachedLabelMap: Record<string, string> = {};

function notify(): void {
  for (const listener of listeners) listener();
}

export function getFieldCatalog(): FieldCatalog {
  return currentCatalog;
}

export function setFieldCatalog(catalog: FieldCatalog): void {
  currentCatalog = catalog;
  hydrated = true;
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

export function ensureFieldCatalog(): Promise<FieldCatalog> {
  if (hydrated) return Promise.resolve(currentCatalog);
  if (!inflight) {
    inflight = api
      .fieldCatalog()
      .then((catalog) => {
        setFieldCatalog(catalog);
        return catalog;
      })
      .catch(() => currentCatalog)
      .finally(() => {
        inflight = null;
      });
  }
  return inflight;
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

export function getBuiltinFormulaPrefix(): string {
  return getFieldCatalog().builtin_formula_prefix;
}
