import { List, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";

import { marketForCode } from "../lib/graph";
import { Empty, Field, Section } from "../inspector-primitives";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function SecuritiesInspector({ config: c, onChange }: NodeInspectorProps<"securities">) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const handleAdd = () => {
    const raw = draft.trim().toUpperCase();
    const match = raw.match(/^(?:(SH|SZ)\.)?(\d{6})$/);
    const code = match?.[2] ?? "";
    const market = marketForCode(code);
    if (!match || !market || (match[1] && match[1] !== market)) {
      setError("请输入受支持的 6 位沪深普通 A 股或场内 ETF 代码");
      return;
    }
    if (c.securities.some((s) => s.market === market && s.code === code)) {
      setError(`已包含 ${market}.${code}`);
      return;
    }
    setError(null);
    setDraft("");
    onChange({ ...c, securities: [...c.securities, { market, code, name: null }] });
  };

  return (
    <Section title="指定股票" aside={`已选 ${c.securities.length} 只`}>
      <Field label="添加证券代码">
        <div className="flex items-center gap-1.5">
          <Input
            aria-label="添加证券代码"
            placeholder="如 600519 或 510300"
            value={draft}
            onChange={(event) => {
              setDraft(event.target.value);
              if (error) setError(null);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                handleAdd();
              }
            }}
          />
          <Button type="button" size="sm" variant="secondary" onClick={handleAdd}>
            添加
          </Button>
        </div>
        {error && <p className="text-2xs text-fail-fg">{error}</p>}
      </Field>
      {c.securities.length ? (
        <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg bg-inset/65">
          {c.securities.map((sec) => (
            <div
              key={`${sec.market}.${sec.code}`}
              className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-xs"
            >
              <span className="font-mono text-foreground tabular-nums">
                {sec.market}.{sec.code}
                {sec.name ? ` ${sec.name}` : ""}
              </span>
              <button
                type="button"
                aria-label={`移除 ${sec.market}.${sec.code}`}
                onClick={() =>
                  onChange({
                    ...c,
                    securities: c.securities.filter(
                      (item) => !(item.market === sec.market && item.code === sec.code),
                    ),
                  })
                }
                className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-fail-fg"
              >
                <Trash2 className="size-3" />
              </button>
            </div>
          ))}
        </div>
      ) : (
        <Empty>尚未指定股票</Empty>
      )}
    </Section>
  );
}

export const securitiesDescriptor: NodeDescriptor<"securities"> = {
  kind: "securities",
  visual: {
    icon: List,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  summary(c) {
    if (!c.securities.length) return "未指定股票";
    return c.securities.length <= 2
      ? c.securities.map((s) => s.name || `${s.market}.${s.code}`).join("、")
      : `${c.securities.length} 只指定股票`;
  },
  summaryLines(c) {
    const missing = !c.securities.length;
    return {
      primary: missing
        ? "未指定股票"
        : c.securities.slice(0, 2).map((s) => s.name || `${s.market}.${s.code}`).join("、") +
          (c.securities.length > 2 ? ` 等 ${c.securities.length} 只` : ""),
      secondary: missing ? undefined : `共 ${c.securities.length} 只固定标的`,
      unconfigured: missing,
    };
  },
  Inspector: SecuritiesInspector,
};
