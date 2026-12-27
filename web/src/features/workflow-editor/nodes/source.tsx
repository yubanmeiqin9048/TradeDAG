import { Database } from "lucide-react";

import {
  encodeSourceRef,
  formatSourceRefLabel,
  parseSourceRef,
  resolveSourceRef,
  sourceSelectorGroups,
} from "@/shared/lib/source-catalog";
import { Banner } from "@/shared/ui/banner";
import {
  Select as SelectPrimitive,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/select";

import { strategyLabel } from "../lib/node-summary-helpers";
import { Field, Section } from "../inspector-primitives";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function SourceInspector({ config: c, onChange, catalog }: NodeInspectorProps<"source">) {
  const ref = { plugin_id: c.plugin_id, strategy_id: c.strategy_id };
  const encoded = encodeSourceRef(c.plugin_id, c.strategy_id);
  const status = resolveSourceRef(ref, catalog.strategies);
  const groups = sourceSelectorGroups(catalog.strategies);
  const hasOptions = groups.length > 0;
  const staleLabel =
    status.state === "plugin_missing" ||
    status.state === "plugin_unavailable" ||
    status.state === "strategy_missing"
      ? formatSourceRefLabel(ref, catalog.strategies)
      : null;

  return (
    <Section title="选股策略">
      <Field
        label="来源策略"
        hint={
          hasOptions
            ? undefined
            : "尚无可用的选股来源策略，请先在插件管理中启用选股来源插件"
        }
      >
        <SelectPrimitive
          value={encoded || null}
          items={[
            ...(staleLabel && encoded ? [{ value: encoded, label: staleLabel }] : []),
            ...groups.flatMap((g) => g.options.map((opt) => ({ value: opt.value, label: opt.label }))),
          ]}
          disabled={!hasOptions && !staleLabel}
          onValueChange={(value) => {
            if (!value) return;
            const parsed = parseSourceRef(value);
            if (parsed) onChange({ ...c, plugin_id: parsed.plugin_id, strategy_id: parsed.strategy_id });
          }}
        >
          <SelectTrigger aria-label="来源策略">
            <SelectValue placeholder="选择策略" />
          </SelectTrigger>
          <SelectContent>
            {staleLabel && encoded && (
              <SelectGroup>
                <SelectLabel>当前引用（不可用）</SelectLabel>
                <SelectItem value={encoded} disabled>
                  {staleLabel}
                </SelectItem>
              </SelectGroup>
            )}
            {groups.map((group) => (
              <SelectGroup key={group.plugin_id}>
                <SelectLabel>{group.plugin_name}</SelectLabel>
                {group.options.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectGroup>
            ))}
          </SelectContent>
        </SelectPrimitive>
      </Field>
      {status.state === "plugin_missing" && (
        <Banner tone="fail" variant="inline">
          引用的选股来源插件「{status.plugin_id}」缺失或未启用，运行时该节点将明确失败。
        </Banner>
      )}
      {status.state === "plugin_unavailable" && (
        <Banner tone="fail" variant="inline">
          选股来源插件「{status.plugin_name}」当前不可用
          {status.reason ? `（${status.reason}）` : ""}，运行时该节点将明确失败。
        </Banner>
      )}
      {status.state === "strategy_missing" && (
        <Banner tone="warn" variant="inline">
          插件「{status.plugin_name}」当前目录中不含策略「{status.strategy_id}」。
        </Banner>
      )}
    </Section>
  );
}

export const sourceDescriptor: NodeDescriptor<"source"> = {
  kind: "source",
  visual: {
    icon: Database,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  summary(c, catalog) {
    return strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog);
  },
  summaryLines(c, catalog) {
    const label = strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog);
    const missing = !c.plugin_id.trim() || !c.strategy_id.trim();
    return {
      primary: missing ? "未选外部策略" : label,
      secondary: missing ? undefined : `来源 ${c.plugin_id}`,
      unconfigured: missing,
    };
  },
  Inspector: SourceInspector,
};
