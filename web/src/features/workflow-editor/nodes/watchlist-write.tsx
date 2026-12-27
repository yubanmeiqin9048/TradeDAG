import { Link } from "@tanstack/react-router";
import { BookmarkPlus } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { WATCHLIST_OPERATION_LABEL } from "@/shared/lib/labels";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Checkbox, CheckboxGroup } from "@/shared/ui/checkbox";
import { Label } from "@/shared/ui/label";

import type { ValueUnit } from "../lib/graph";
import { watchlistLabel } from "../lib/node-summary-helpers";
import { Check, CollapsibleSection, Empty, Field, HelpTip, Section, Segmented, Select } from "../inspector-primitives";
import { useAvailableFields } from "../value-spec-editor";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

interface DetectedComputedField {
  name: string;
  unit: ValueUnit;
  collisionSources: string[];
}

function WatchlistWriteInspector({
  config: c,
  catalog,
  editorContext,
  onChange,
}: NodeInspectorProps<"watchlist_write">) {
  const watchlists = catalog.watchlists ?? [];
  const availableFields = useAvailableFields(editorContext);

  const detectedFields = useMemo<DetectedComputedField[]>(() => {
    const map = new Map<string, DetectedComputedField>();
    for (const field of availableFields) {
      if (field.namespace !== "computed") continue;
      const existing = map.get(field.field);
      const source = field.source_label?.trim();
      if (!existing) {
        map.set(field.field, {
          name: field.field,
          unit: field.unit,
          collisionSources: field.disambiguate_source && source ? [source] : [],
        });
      } else if (field.disambiguate_source && source && !existing.collisionSources.includes(source)) {
        existing.collisionSources.push(source);
      }
    }
    return [...map.values()];
  }, [availableFields]);

  const baseSnapshotItems = useMemo(() => {
    const items = ["入池价格", "入池时间", "来源"];
    if (availableFields.some((f) => f.namespace === "sort" && f.field === "rank")) {
      items.push("排序名次");
    }
    if (availableFields.some((f) => f.namespace === "sort" && f.field === "score")) {
      items.push("排序得分");
    }
    return items;
  }, [availableFields]);

  const selectedNames = useMemo(
    () => (c.capture_fields ?? []).map((name) => name.trim()).filter(Boolean),
    [c.capture_fields],
  );
  const detectedSet = useMemo(() => new Set(detectedFields.map((f) => f.name)), [detectedFields]);
  const validSelected = useMemo(
    () => selectedNames.filter((name) => detectedSet.has(name)),
    [selectedNames, detectedSet],
  );
  const missingSelected = useMemo(
    () => selectedNames.filter((name) => !detectedSet.has(name)),
    [selectedNames, detectedSet],
  );

  const [captureMode, setCaptureMode] = useState<"all" | "selected">(
    selectedNames.length > 0 ? "selected" : "all",
  );
  useEffect(() => {
    setCaptureMode(selectedNames.length > 0 ? "selected" : "all");
  }, [editorContext?.nodeId]);
  useEffect(() => {
    if (selectedNames.length > 0) {
      setCaptureMode("selected");
    }
  }, [selectedNames.length]);

  const effectiveMode: "all" | "selected" = selectedNames.length > 0 ? "selected" : captureMode;
  const activeFieldNames = useMemo(
    () => (effectiveMode === "selected" && selectedNames.length > 0 ? new Set(selectedNames) : detectedSet),
    [effectiveMode, selectedNames, detectedSet],
  );
  const collidedFields = useMemo(
    () => detectedFields.filter((f) => f.collisionSources.length > 1 && activeFieldNames.has(f.name)),
    [detectedFields, activeFieldNames],
  );

  const snapshotAside =
    detectedFields.length === 0 && missingSelected.length === 0
      ? "基础快照"
      : effectiveMode === "all"
        ? `自动 · 全部 ${detectedFields.length} 项`
        : selectedNames.length === 0
          ? "未选（默认全部）"
          : detectedFields.length > 0
            ? `已选 ${selectedNames.length} / ${detectedFields.length} 项`
            : `已选 ${selectedNames.length} 项`;

  const [snapshotOpen, setSnapshotOpen] = useState(
    () => selectedNames.length > 0 || missingSelected.length > 0 || collidedFields.length > 0,
  );
  useEffect(() => {
    if (missingSelected.length > 0 || collidedFields.length > 0) {
      setSnapshotOpen(true);
    }
  }, [missingSelected.length, collidedFields.length]);

  return (
    <>
      <Section title="写入目标与方式">
        <Field label="目标股票池">
          {watchlists.length ? (
            <Select
              ariaLabel="目标股票池"
              value={c.watchlist_id}
              placeholder="请选择股票池…"
              options={watchlists.map((w) => [
                w.watchlist_id,
                `${w.name}（${w.lifetime === "trading_day" ? "当日有效" : "长期有效"}）`,
              ])}
              onChange={(watchlist_id) => onChange({ ...c, watchlist_id })}
            />
          ) : (
            <Empty>
              尚无股票池，请先在{" "}
              <Link to="/watchlists" className="underline">
                股票池管理
              </Link>{" "}
              创建
            </Empty>
          )}
        </Field>
        <Field
          label="写入方式"
          tip="添加：仅加入归属明确成员，已有成员默认保留首次快照。覆盖：用本次名单替换原池，存在未知或读取失败时保留原池。移除：仅移除归属明确成员，不影响持仓。"
        >
          <Segmented
            label="写入方式"
            value={c.operation}
            options={[
              ["add", "添加"],
              ["replace", "覆盖"],
              ["remove", "移除"],
            ]}
            onChange={(operation) =>
              onChange({
                ...c,
                operation,
                update_existing: operation === "add" ? Boolean(c.update_existing) : false,
              })
            }
          />
        </Field>
        {c.operation === "add" && (
          <div className="flex items-center gap-1">
            <Check
              checked={Boolean(c.update_existing)}
              label="更新已有成员快照"
              onChange={(update_existing) => onChange({ ...c, update_existing })}
            />
            <HelpTip
              label="更新已有成员快照说明"
              content="勾选后，池中已有股票会用本次报价、名次、评分及计算字段刷新快照。"
            />
          </div>
        )}
      </Section>

      {c.operation !== "remove" && (
        <CollapsibleSection
          title="入池快照"
          summary={snapshotAside}
          open={snapshotOpen}
          onOpenChange={setSnapshotOpen}
        >
          <div className="flex flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
            <span className="shrink-0">基础字段</span>
            {baseSnapshotItems.map((label) => (
              <Badge key={label}>{label}</Badge>
            ))}
          </div>

          {detectedFields.length > 0 && (
            <>
              <Field
                label="计算字段捕获"
                tip={
                  effectiveMode === "all"
                    ? "自动保存到达本节点的全部命名计算字段，上游增删字段时同步更新。"
                    : "仅保存勾选的计算字段；不勾选时默认保存全部。"
                }
              >
                <Segmented
                  label="计算字段捕获方式"
                  value={effectiveMode}
                  options={[
                    ["all", "全部上游字段（自动）"],
                    ["selected", "仅捕获所选字段"],
                  ]}
                  onChange={(mode) => {
                    setCaptureMode(mode);
                    if (mode === "all" && selectedNames.length > 0) {
                      onChange({ ...c, capture_fields: [] });
                    }
                  }}
                />
              </Field>

              {effectiveMode === "all" ? (
                <div className="flex flex-wrap gap-1.5" aria-label="自动捕获的上游计算字段">
                  {detectedFields.map((item) => (
                    <span
                      key={item.name}
                      className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset/45 px-2 py-0.5 font-mono text-2xs text-foreground"
                    >
                      <span>{item.name}</span>
                    </span>
                  ))}
                </div>
              ) : (
                <div className="flex flex-col gap-2">
                  <div className="flex items-center justify-end gap-1">
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-2xs"
                      disabled={validSelected.length === detectedFields.length}
                      onClick={() =>
                        onChange({
                          ...c,
                          capture_fields: [...detectedFields.map((f) => f.name), ...missingSelected],
                        })
                      }
                    >
                      全选
                    </Button>
                    {validSelected.length > 0 && (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-1.5 text-2xs"
                        onClick={() => onChange({ ...c, capture_fields: [...missingSelected] })}
                      >
                        清空
                      </Button>
                    )}
                  </div>
                  <CheckboxGroup
                    aria-label="捕获计算字段"
                    className="flex flex-wrap gap-1.5"
                    value={validSelected}
                    onValueChange={(picked) => {
                      const pickedSet = new Set(picked);
                      const orderedValid = detectedFields
                        .map((f) => f.name)
                        .filter((name) => pickedSet.has(name));
                      onChange({ ...c, capture_fields: [...orderedValid, ...missingSelected] });
                    }}
                  >
                    {detectedFields.map((item) => (
                      <Label
                        key={item.name}
                        className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border-soft bg-card px-2.5 py-1 font-mono text-xs font-normal text-body transition-colors hover:border-input has-data-checked:border-primary/40 has-data-checked:bg-primary/10 has-data-checked:font-medium has-data-checked:text-foreground"
                      >
                        <Checkbox className="size-3.5" value={item.name} />
                        <span>{item.name}</span>
                      </Label>
                    ))}
                  </CheckboxGroup>
                </div>
              )}
            </>
          )}

          {missingSelected.length > 0 && (
            <Banner tone="warn" variant="inline" className="flex-col items-stretch gap-2 rounded-lg px-2.5 py-2">
              <div className="text-2xs leading-snug">
                上游未检测到已选捕获字段：<span className="font-mono font-medium">{missingSelected.join("、")}</span>
              </div>
              <div className="flex justify-end">
                <Button
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-2xs"
                  onClick={() => {
                    if (validSelected.length === 0) {
                      setCaptureMode("all");
                    }
                    onChange({ ...c, capture_fields: validSelected });
                  }}
                >
                  移除失效字段
                </Button>
              </div>
            </Banner>
          )}

          {collidedFields.length > 0 && (
            <p className="text-2xs leading-snug text-warn-fg">
              上游多个计算节点输出了同名字段（{collidedFields.map((f) => f.name).join("、")}
              ），入池快照按名称仅保留一份，建议在上游区分字段命名。
            </p>
          )}
        </CollapsibleSection>
      )}
    </>
  );
}

export const watchlistWriteDescriptor: NodeDescriptor<"watchlist_write"> = {
  kind: "watchlist_write",
  visual: {
    icon: BookmarkPlus,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  summary(c, catalog) {
    const target = c.watchlist_id.trim() ? watchlistLabel(c.watchlist_id, catalog) : "未选股票池";
    const op = WATCHLIST_OPERATION_LABEL[c.operation];
    const extra: string[] = [];
    if (c.operation === "add" && c.update_existing) extra.push("更新已有快照");
    if (c.operation !== "remove" && (c.capture_fields?.length ?? 0) > 0) {
      extra.push(`捕获 ${c.capture_fields!.length} 字段`);
    }
    return extra.length ? `${op} → ${target} · ${extra.join(" · ")}` : `${op} → ${target}`;
  },
  summaryLines(c, catalog) {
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
  },
  Inspector: WatchlistWriteInspector,
};
