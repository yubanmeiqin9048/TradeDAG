import type { BacktestAssumptionsSummary } from "@/shared/api/resources";
import { securityText } from "@/shared/components/security-label";
import { fieldLabel } from "@/shared/lib/field-catalog";
import { Button } from "@/shared/ui/button";

type DataIssues = NonNullable<BacktestAssumptionsSummary["data_issues"]>;
type IssueGroup = DataIssues["groups"][number];

export interface IssueTarget {
  group: IssueGroup;
  sample: IssueGroup["samples"][number];
}

export function issueField(field: string | null | undefined): string {
  if (!field) return "";
  const label = fieldLabel("market", field);
  return label ? `${label}（${field}）` : field;
}

function IssueHeading({ group }: { group: IssueGroup }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 font-medium">
      <span className="text-foreground">{group.source_node_name}</span>
      <span className="text-fail-fg">{group.reason}</span>
      {group.output && <span title={group.formula_id ?? undefined}>公式输出 {group.output}</span>}
      {group.function && <span>函数 {group.function}</span>}
      {group.field && <span>字段 {issueField(group.field)}</span>}
    </div>
  );
}

export function IssueEvidence({ group, sample }: { group?: IssueGroup; sample: IssueTarget["sample"] }) {
  return (
    <div className="min-w-0 flex-1 space-y-0.5 break-words text-2xs">
      {group && <IssueHeading group={group} />}
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-mono text-muted-foreground">{sample.trading_date}</span>
        {sample.security && <span>{securityText(sample.security)}</span>}
      </div>
      {sample.impacts.length > 0 && (
        <div className="text-body">
          下游影响 {sample.impacts.map((impact) => (
            <span key={impact.node_id} className="mr-2 inline-block">
              {impact.node_name} · {impact.status === "blocked" && "已阻断 · "}{impact.reason}
            </span>
          ))}
          {sample.affected_node_count > sample.impacts.length && <>等 {sample.affected_node_count} 个节点</>}
        </div>
      )}
    </div>
  );
}

export function DataIssueList({ issues, onTrace, expanded = false }: {
  issues: DataIssues;
  onTrace?: (target: IssueTarget) => void;
  expanded?: boolean;
}) {
  const shown = issues.groups.reduce((sum, group) => sum + group.root_count, 0);
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap gap-x-3 font-medium text-fail-fg">
        <span>根因 {issues.root_count} 次</span>
        <span>下游传播 {issues.propagation_count} 次</span>
        <span>节点阻断 {issues.blocked_node_count} 次</span>
        <span>覆盖失败 {issues.replace_failure_count} 次</span>
        <span>涉及 {issues.affected_day_count} 个交易日、{issues.affected_security_count} 只证券</span>
      </div>
      <p className="text-muted-foreground">
        同一轮次、源节点和证券的同一问题只计一次。下游传播按节点和跳过的证券去重，阻断与覆盖失败按轮次和节点去重。
        {shown < issues.root_count && <>仅列出前 {issues.groups.length} 组。</>}
      </p>
      <ul
        aria-label="数据异常原因列表"
        className={
          expanded
            ? "max-h-[540px] divide-y divide-border-soft overflow-y-auto rounded-lg border border-fail-border/60 bg-card/85 px-3"
            : "max-h-72 divide-y divide-border-soft overflow-y-auto"
        }
      >
        {issues.groups.map((group, index) => (
          <li key={index} className="space-y-1 py-1.5">
            <IssueHeading group={group} />
            <div className="text-muted-foreground">
              根因 {group.root_count} 次 · 传播 {group.propagation_count} 次 · {group.affected_day_count} 个交易日 · {group.affected_security_count} 只证券
              {group.blocked_node_count > 0 && <> · 阻断 {group.blocked_node_count} 次</>}
              {group.replace_failure_count > 0 && <> · 覆盖失败 {group.replace_failure_count} 次</>}
              {group.root_count > group.samples.length && <> · 展示 {group.samples.length} 个样本</>}
            </div>
            {group.samples.map((sample, sampleIndex) => (
              <div key={sampleIndex} className="flex flex-wrap items-start justify-between gap-1.5">
                <IssueEvidence sample={sample} />
                {onTrace && (
                  <Button
                    variant="secondary"
                    size="sm"
                    className="h-6 shrink-0 px-2 text-2xs"
                    onClick={() => onTrace({ group, sample })}
                  >
                    查看第 {sample.sequence} 轮
                  </Button>
                )}
              </div>
            ))}
          </li>
        ))}
      </ul>
    </div>
  );
}
