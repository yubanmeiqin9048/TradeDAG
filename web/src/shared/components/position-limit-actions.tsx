import type { PositionLimitActionRecord } from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import {
  POSITION_LIMIT_DURATION_LABEL,
  POSITION_LIMIT_OPERATION_LABEL,
  POSITION_LIMIT_OUTCOME_LABEL,
} from "@/shared/lib/labels";
import { Badge } from "@/shared/ui/badge";

function formatPct(raw: string): string {
  const num = Number(raw);
  if (!Number.isFinite(num)) return raw;
  return `${Number((num * 100).toFixed(2))}%`;
}

export function PositionLimitActionsList({
  actions,
  unitNameOf,
  title,
  testId = "position-limit-actions",
}: {
  actions: readonly PositionLimitActionRecord[];
  unitNameOf: (unitId: string) => string;
  title?: string;
  testId?: string;
}) {
  if (!actions.length) return null;

  return (
    <div data-testid={testId} className="flex flex-col gap-1.5">
      {title && <span className="text-2xs font-medium text-muted-foreground">{title}</span>}
      <div className="divide-y divide-border-soft overflow-hidden rounded-lg border border-border-soft bg-inset/45">
        {actions.map((action, idx) => {
          const [outcomeLabel, outcomeTone] = POSITION_LIMIT_OUTCOME_LABEL[action.outcome];
          const prevText = formatPct(action.previous_effective_pct);
          const targetText = formatPct(action.target_pct);
          const appliedText = formatPct(action.applied_effective_pct);
          return (
            <div
              key={`${action.unit_id}-${idx}`}
              className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-3 py-1.5 text-2xs"
            >
              <EnvironmentPill environment={action.environment} />
              <span className="font-medium text-foreground">{unitNameOf(action.unit_id)}</span>
              <Badge tone="mute">
                {POSITION_LIMIT_DURATION_LABEL[action.duration]} · {POSITION_LIMIT_OPERATION_LABEL[action.operation]}
              </Badge>
              <span className="font-mono text-body tabular-nums">
                {prevText} → <b className="font-semibold text-foreground">{appliedText}</b>
                <span className="ml-1 text-faint">（目标 {targetText}）</span>
              </span>
              <div className="ml-auto flex items-center gap-1.5">
                <Badge tone={outcomeTone}>{outcomeLabel}</Badge>
              </div>
              {action.reason && (
                <span className="basis-full text-2xs text-muted-foreground">{action.reason}</span>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
