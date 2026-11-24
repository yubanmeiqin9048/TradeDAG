/**
 * 触发与期限：仅手动、固定间隔或每日时刻；窗口为北京时间左闭右开。合法性由本地与后端校验判定。
 * 放在编辑器右侧配置栏（未选中节点时显示），按单列排布。
 */
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NumberInput } from "@/components/ui/number-input";
import type { Graph } from "@/lib/graph";

import { Field, Segmented } from "./node-form";

type Mode = "manual" | "interval" | "daily";
type Win = { start: string; end: string };

export function ScheduleForm({
  graph,
  onChange,
}: {
  graph: Graph;
  onChange: (g: Graph) => void;
}) {
  const [mode, setMode] = useState<Mode>(
    graph.interval_seconds != null
      ? "interval"
      : graph.daily_times?.length
        ? "daily"
        : "manual",
  );
  const [times, setTimes] = useState((graph.daily_times ?? []).join(", "));
  const windows = graph.windows ?? [];
  const setWindows = (w: Win[]) => onChange({ ...graph, windows: w });
  const putWindow = (i: number, w: Win) =>
    setWindows(windows.map((x, j) => (j === i ? w : x)));

  const pickMode = (m: Mode) => {
    setMode(m);
    if (m !== "daily") setTimes("");
    if (m === "manual")
      onChange({ ...graph, interval_seconds: null, daily_times: [] });
    else if (m === "interval")
      onChange({
        ...graph,
        interval_seconds: graph.interval_seconds ?? 60,
        daily_times: [],
      });
    else onChange({ ...graph, interval_seconds: null });
  };

  return (
    <div className="flex flex-col gap-3">
      <Field label="触发方式">
        <Segmented
          label="触发方式"
          value={mode}
          options={[
            ["manual", "仅手动"],
            ["interval", "固定间隔"],
            ["daily", "每日时刻"],
          ]}
          onChange={pickMode}
        />
      </Field>
      {mode === "interval" && (
        <Field label="间隔（秒）">
          <NumberInput
            aria-label="间隔秒数"
            integer
            value={graph.interval_seconds ?? 60}
            onChange={(v) => onChange({ ...graph, interval_seconds: v })}
          />
        </Field>
      )}
      {mode === "daily" && (
        <Field label="每日时刻" hint="北京时间，逗号分隔，如 09:31, 10:00">
          <Input
            className="font-mono"
            value={times}
            onChange={(e) => {
              setTimes(e.target.value);
              onChange({
                ...graph,
                daily_times: e.target.value.split(/[,，\s]+/).filter(Boolean),
              });
            }}
          />
        </Field>
      )}
      <Field label="触发窗口（北京时间，左闭右开）">
        <div className="flex flex-col gap-1.5">
          {windows.map((w, i) => (
            <div key={i} className="flex items-center gap-1.5">
              <Input
                aria-label="窗口开始"
                className="font-mono"
                value={w.start}
                onChange={(e) =>
                  putWindow(i, { ...w, start: e.target.value.trim() })
                }
              />
              <span className="text-2xs text-faint">至</span>
              <Input
                aria-label="窗口结束"
                className="font-mono"
                value={w.end}
                onChange={(e) =>
                  putWindow(i, { ...w, end: e.target.value.trim() })
                }
              />
              <Button
                size="sm"
                variant="ghost"
                className="shrink-0 px-1.5"
                aria-label="删除窗口"
                title="删除窗口"
                onClick={() => setWindows(windows.filter((_, j) => j !== i))}
              >
                <Trash2 />
              </Button>
            </div>
          ))}
          {!windows.length && (
            <p className="text-2xs text-faint">
              未设置窗口{mode !== "manual" && "；自动触发须配置窗口"}
            </p>
          )}
          <Button
            size="sm"
            variant="ghost"
            className="self-start"
            onClick={() =>
              setWindows([
                ...windows,
                windows.length
                  ? { start: "13:00:00", end: "15:00:00" }
                  : { start: "09:30:00", end: "11:30:00" },
              ])
            }
          >
            <Plus />
            添加窗口
          </Button>
        </div>
      </Field>
      <div className="grid grid-cols-3 gap-2 border-t border-border-soft pt-3">
        <Field label="整轮时限（秒）">
          <NumberInput
            aria-label="整轮时限"
            integer
            value={graph.run_seconds ?? 300}
            onChange={(run_seconds) => onChange({ ...graph, run_seconds })}
          />
        </Field>
        <Field label="实时结果（秒）">
          <NumberInput
            aria-label="实时结果时限"
            integer
            value={graph.result_seconds ?? 60}
            onChange={(result_seconds) => onChange({ ...graph, result_seconds })}
          />
        </Field>
        <Field label="计划确认（秒）">
          <NumberInput
            aria-label="计划确认时限"
            integer
            value={graph.plan_seconds ?? 60}
            onChange={(plan_seconds) => onChange({ ...graph, plan_seconds })}
          />
        </Field>
      </div>
    </div>
  );
}
