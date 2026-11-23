import type { ProblemLike } from "../../api/client";
import type { Graph } from "../../api/types";
import { Button, Field, IconButton, Select, TextInput } from "../../components/ui";
import { fieldErrorClass, fieldHintClass, fieldLabelClass, sideTitleClass } from "../../lib/styles";
import { normalizeTime, scheduleMode, type ScheduleMode } from "./helpers";

// 调度字段与服务端 Graph 一致：窗口为北京时间左闭右开，固定间隔与每日时刻二选一。

type Schedule = Pick<Graph, "windows" | "interval_seconds" | "daily_times">;

const ROW = "grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-1.5";
const TIME_ROW = "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-1.5";
const SCHEDULE_FIELDS = new Set(["windows", "interval_seconds", "daily_times"]);

type Props = {
  graph: Graph;
  disabled?: boolean;
  problem?: ProblemLike | null;
  onChange: (patch: Partial<Schedule>) => void;
};

export function ScheduleEditor({ graph, disabled = false, problem, onChange }: Props) {
  const mode = scheduleMode(graph);
  const { windows, daily_times: dailyTimes } = graph;
  const error = problem?.field && SCHEDULE_FIELDS.has(problem.field) ? problem.message : null;

  const setMode = (next: ScheduleMode) =>
    onChange(
      next === "interval"
        ? { interval_seconds: 60, daily_times: [] }
        : next === "daily"
          ? { interval_seconds: null, daily_times: [windows[0]?.start ?? "09:30:00"] }
          : { interval_seconds: null, daily_times: [] },
    );

  const setWindow = (index: number, key: "start" | "end", value: string) => {
    const time = normalizeTime(value);
    if (!time) return;
    onChange({ windows: windows.map((window, i) => (i === index ? { ...window, [key]: time } : window)) });
  };

  const addWindow = () =>
    onChange({
      windows: [...windows, windows.length ? { start: "13:00:00", end: "15:00:00" } : { start: "09:30:00", end: "11:30:00" }],
    });

  const setDailyTime = (index: number, value: string) => {
    const time = normalizeTime(value);
    if (!time) return;
    onChange({ daily_times: dailyTimes.map((entry, i) => (i === index ? time : entry)) });
  };

  return (
    <section className="flex flex-col gap-2 border-b border-line pb-2.5" aria-label="调度">
      <div className={sideTitleClass}>
        <span>调度</span>
      </div>
      <Field label="触发方式">
        <Select value={mode} disabled={disabled} onChange={(event) => setMode(event.target.value as ScheduleMode)}>
          <option value="manual">仅手动</option>
          <option value="interval">固定间隔</option>
          <option value="daily">每日时刻</option>
        </Select>
      </Field>

      <div className="flex flex-col gap-1.5">
        <span className={fieldLabelClass}>北京时间窗口</span>
        {windows.map((window, index) => (
          <div key={index} className={ROW}>
            <TextInput
              type="time"
              step={1}
              aria-label={`窗口 ${index + 1} 开始`}
              value={window.start}
              disabled={disabled}
              onChange={(event) => setWindow(index, "start", event.target.value)}
            />
            <TextInput
              type="time"
              step={1}
              aria-label={`窗口 ${index + 1} 结束`}
              value={window.end}
              disabled={disabled}
              onChange={(event) => setWindow(index, "end", event.target.value)}
            />
            <IconButton
              icon="trash"
              label={`删除窗口 ${index + 1}`}
              disabled={disabled}
              onClick={() => onChange({ windows: windows.filter((_, i) => i !== index) })}
            />
          </div>
        ))}
        <span className={fieldHintClass}>左闭右开，多个窗口须递增且不重叠；自动触发至少需要一个窗口。</span>
        <div>
          <Button size="sm" icon="plus" disabled={disabled} onClick={addWindow}>
            添加窗口
          </Button>
        </div>
      </div>

      {mode === "interval" ? (
        <Field label="间隔（秒）" hint="从每个窗口的开始时刻起按间隔触发。">
          <TextInput
            type="number"
            min={1}
            step={1}
            value={graph.interval_seconds ?? ""}
            disabled={disabled}
            onChange={(event) => onChange({ interval_seconds: Math.trunc(Number(event.target.value)) || 0 })}
          />
        </Field>
      ) : null}

      {mode === "daily" ? (
        <div className="flex flex-col gap-1.5">
          <span className={fieldLabelClass}>每日时刻</span>
          {dailyTimes.map((entry, index) => (
            <div key={index} className={TIME_ROW}>
              <TextInput
                type="time"
                step={1}
                aria-label={`每日时刻 ${index + 1}`}
                value={entry}
                disabled={disabled}
                onChange={(event) => setDailyTime(index, event.target.value)}
              />
              <IconButton
                icon="trash"
                label={`删除每日时刻 ${index + 1}`}
                disabled={disabled || dailyTimes.length === 1}
                onClick={() => onChange({ daily_times: dailyTimes.filter((_, i) => i !== index) })}
              />
            </div>
          ))}
          <span className={fieldHintClass}>每个时刻须唯一且落在某个窗口内。</span>
          <div>
            <Button
              size="sm"
              icon="plus"
              disabled={disabled}
              onClick={() => onChange({ daily_times: [...dailyTimes, dailyTimes[dailyTimes.length - 1] ?? "09:30:00"] })}
            >
              添加时刻
            </Button>
          </div>
        </div>
      ) : null}

      {error ? <span className={fieldErrorClass}>{error}</span> : null}
      <span className={fieldHintClass}>仅在交易日且工作流未暂停时自动触发；手动触发不受窗口限制。改动保存修订后生效。</span>
    </section>
  );
}
