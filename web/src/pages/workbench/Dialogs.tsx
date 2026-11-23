import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { FormulaSnapshot } from "../../api/types";
import { useAsync } from "../../lib/useAsync";
import { shortId } from "../../lib/format";
import { Button, Dialog, ErrorState, Field, IdText, Kv, TextInput, TableSkeleton, EmptyState } from "../../components/ui";
import { sectionStackClass, sectionTitleClass, tableClass, tableWrapClass } from "../../lib/styles";
import { ADJUSTMENT_LABELS, PERIOD_LABELS } from "../../api/types";

export function NameDialog({
  open,
  title,
  description,
  label,
  initial = "",
  confirmLabel,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  open: boolean;
  title: string;
  description?: string;
  label: string;
  initial?: string;
  confirmLabel: string;
  pending: boolean;
  error?: unknown;
  onSubmit: (value: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(initial);

  useEffect(() => {
    if (open) setValue(initial);
  }, [open, initial]);

  const blocked = value.trim().length === 0;

  return (
    <Dialog
      open={open}
      onClose={onCancel}
      title={title}
      description={description}
      width={440}
      dismissible={!pending}
      footer={
        <>
          <Button onClick={onCancel} disabled={pending}>
            取消
          </Button>
          <Button variant="primary" onClick={() => onSubmit(value.trim())} loading={pending} disabled={blocked}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <Field label={label}>
        <TextInput
          autoFocus
          value={value}
          disabled={pending}
          onChange={(event) => setValue(event.currentTarget.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !blocked && !pending) onSubmit(value.trim());
          }}
        />
      </Field>
      {error ? <ErrorState error={error} /> : null}
    </Dialog>
  );
}

export function SnapshotDialog({ snapshotId, onClose }: { snapshotId: string | null; onClose: () => void }) {
  const snapshot = useAsync<FormulaSnapshot | undefined>(
    () => (snapshotId ? api.runs.snapshot(snapshotId) : Promise.resolve(undefined)),
    [snapshotId],
  );

  return (
    <Dialog
      open={Boolean(snapshotId)}
      onClose={onClose}
      title="轮次公式快照"
      description="快照固定轮次启动时的公式内容、参数与输入口径；后续修改公式不改变该轮次。"
      width={620}
      footer={<Button onClick={onClose}>关闭</Button>}
    >
      {snapshot.status === "loading" ? <TableSkeleton rows={4} columns={2} /> : null}
      {snapshot.status === "error" ? <ErrorState error={snapshot.error} onRetry={snapshot.reload} /> : null}
      {snapshot.data ? (
        <div className={sectionStackClass}>
          <Kv
            items={[
              ["快照", <IdText key="snapshot" value={snapshot.data.snapshot_id} length={12} label="快照 ID" />],
              ["轮次", <IdText key="run" value={snapshot.data.run_id} length={10} label="轮次 ID" />],
              ["公式", `${snapshot.data.definition.name} · ${shortId(snapshot.data.definition.formula_id, 10)}`],
              ["选定输出", snapshot.data.use.output],
              [
                "输入口径",
                `${PERIOD_LABELS[snapshot.data.use.inputs.period]} · ${
                  ADJUSTMENT_LABELS[snapshot.data.use.inputs.adjustment]
                } · ${snapshot.data.use.inputs.window} 根${
                  snapshot.data.use.inputs.include_in_progress ? " · 含进行中" : ""
                }`,
              ],
              [
                "参数",
                Object.entries(snapshot.data.use.parameters)
                  .map(([key, value]) => `${key}=${value}`)
                  .join(" · ") || "—",
              ],
            ]}
          />
          <div>
            <div className={sectionTitleClass}>公式内容</div>
            <pre className="m-0 max-h-[220px] overflow-auto rounded-md border border-line bg-panel-subtle px-3 py-2.5 font-code text-[11.5px] leading-[1.55] whitespace-pre-wrap [overflow-wrap:anywhere]">{snapshot.data.definition.text || "（空）"}</pre>
          </div>
          <div>
            <div className={sectionTitleClass}>定义参数与输出</div>
            <div className={sectionStackClass}>
              {snapshot.data.definition.parameters.length === 0 ? (
                <EmptyState title="没有参数" description="该快照没有声明参数。" />
              ) : (
                <div className={tableWrapClass}>
                  <table className={tableClass}>
                    <thead>
                      <tr>
                        <th>参数</th>
                        <th>类型</th>
                        <th className="num">默认</th>
                        <th className="num">最小</th>
                        <th className="num">最大</th>
                      </tr>
                    </thead>
                    <tbody>
                      {snapshot.data.definition.parameters.map((parameter) => (
                        <tr key={parameter.name}>
                          <td>{parameter.name}</td>
                          <td>{parameter.kind === "integer" ? "整数" : "数值"}</td>
                          <td className="num">{parameter.default}</td>
                          <td className="num">{parameter.minimum}</td>
                          <td className="num">{parameter.maximum}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <div className={sectionTitleClass}>输出</div>
              {snapshot.data.definition.outputs.map((output) => (
                <div
                  className="flex items-baseline justify-between gap-2 border-b border-line-soft pb-[5px] text-micro last:border-b-0 [&_b]:text-meta [&_b]:font-semibold"
                  key={output.name}
                >
                  <b>{output.name}</b>
                  <span className="text-muted">{output.kind === "signal" ? "信号（0/1）" : "数值"}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : null}
    </Dialog>
  );
}
