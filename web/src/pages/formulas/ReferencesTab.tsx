import type { FormulaReference, Page } from "../../api/types";
import { PERIOD_LABELS } from "../../api/types";
import type { AsyncResult } from "../../lib/useAsync";
import {
  Button,
  EmptyState,
  ErrorState,
  Notice,
  TableSkeleton,
  TableWrap,
  cx,
} from "../../components/ui";
import { buttonClass, fieldHintClass, tableClass } from "../../lib/styles";
import { shortId } from "../../lib/format";
import { formatParameters, REFERENCE_CONTEXT_LABELS, referenceHref } from "./helpers";

export function ReferencesTab({
  stored,
  references,
}: {
  stored: boolean;
  references: AsyncResult<Page<FormulaReference> | undefined>;
}) {
  if (!stored) {
    return (
      <Notice tone="muted" title="保存后可查看引用">
        引用按当前保存修订统计；未保存的公式草稿还没有工作流节点引用它。
      </Notice>
    );
  }

  if (references.status === "loading" && !references.data) {
    return <TableSkeleton rows={4} columns={7} />;
  }

  if (references.error && !references.data) {
    return <ErrorState error={references.error} onRetry={references.reload} />;
  }

  if (!references.data || references.data.items.length === 0) {
    return (
      <EmptyState
        icon="link"
        title="还没有保存修订引用此公式"
        description="在节点参数里选择此公式并保存修订后，这里会按修订、节点和候选/持仓上下文列出引用。"
      />
    );
  }

  return (
    <div>
      {references.error ? (
        <Notice
          tone="warning"
          title="引用可能不是最新"
          actions={
            <Button size="sm" onClick={references.reload}>
              重试
            </Button>
          }
        >
          {references.error instanceof Error ? references.error.message : "读取引用失败。"}
        </Notice>
      ) : null}
      <TableWrap>
        <table className={tableClass}>
          <thead>
            <tr>
              <th>工作流</th>
              <th>修订</th>
              <th>节点</th>
              <th>上下文</th>
              <th>输出</th>
              <th>参数</th>
              <th>输入</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {references.data.items.map((reference, index) => (
              <tr
                key={`${reference.revision_id}:${reference.node_id}:${reference.context}:${index}`}
              >
                <td>
                  <code className="font-code" title={reference.workflow_id}>{shortId(reference.workflow_id, 8)}</code>
                </td>
                <td>
                  <code className="font-code" title={reference.revision_id}>{shortId(reference.revision_id, 8)}</code>
                </td>
                <td>
                  <code className="font-code" title={reference.node_id}>{reference.node_id}</code>
                </td>
                <td>{REFERENCE_CONTEXT_LABELS[reference.context]}</td>
                <td>{reference.use.output}</td>
                <td className="text-meta text-muted">{formatParameters(reference.use.parameters)}</td>
                <td className="text-meta text-muted">
                  {PERIOD_LABELS[reference.use.inputs.period]} · {reference.use.inputs.window} 根
                </td>
                <td>
                  <a
                    className={buttonClass("ghost", "sm")}
                    href={referenceHref(reference)}
                    target="_blank"
                    rel="noreferrer"
                  >
                    定位
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <div className={cx(fieldHintClass, "mt-1.5")}>
        共 {references.data.total} 处引用
        {references.data.total > references.data.items.length
          ? `，当前显示前 ${references.data.items.length} 处`
          : ""}
        。定位会在新标签页打开对应工作流和节点，不影响当前编辑。
      </div>
    </div>
  );
}
