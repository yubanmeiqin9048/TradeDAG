import type { BookedFill, Order, OrderEvidence, Page, Plan } from "../../api/types";
import {
  ACCEPTANCE_LABELS,
  CANCEL_LABELS,
  EVIDENCE_FACT_LABELS,
  RECONCILIATION_LABELS,
  SEND_STATE_LABELS,
  TERMINATION_LABELS,
} from "../../api/types";
import {
  Button,
  EmptyState,
  ErrorState,
  IdText,
  Kv,
  Notice,
  StatusPill,
  TableSkeleton,
  TableWrap,
} from "../../components/ui";
import {
  formatDateTime,
  formatMoney,
  formatPrice,
  formatShares,
  shortId,
  sideText,
} from "../../lib/format";
import type { AsyncResult } from "../../lib/useAsync";
import { orderSummary, orderTone, reconciliationTone } from "../workbench/helpers";

export function OrderDetail({
  order,
  plan,
  fills,
  evidence,
  loading,
  error,
  onRetry,
  onClose,
  onQuery,
  onCancel,
  onEvidence,
  queryPending,
  cancelPending,
  queryError,
  cancelError,
  onClearQueryError,
  onClearCancelError,
}: {
  order: Order | undefined;
  plan: Plan | undefined;
  fills: AsyncResult<Page<BookedFill> | undefined>;
  evidence: AsyncResult<Page<OrderEvidence> | undefined>;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  onClose: () => void;
  onQuery: () => void;
  onCancel: () => void;
  onEvidence: () => void;
  queryPending: boolean;
  cancelPending: boolean;
  queryError: unknown;
  cancelError: unknown;
  onClearQueryError: () => void;
  onClearCancelError: () => void;
}) {
  if (loading && !order) return <TableSkeleton rows={8} columns={2} />;
  if (error && !order) return <ErrorState error={error} onRetry={onRetry} />;
  if (!order) {
    return (
      <EmptyState
        icon="execution"
        title="没有找到这张原单"
        description="它可能已超出当前历史范围；从原单列表重新选择。"
      />
    );
  }

  const orderFills = fills.data?.items.filter((fill) => fill.order_id === order.order_id) ?? [];
  const orderEvidence =
    evidence.data?.items.filter((item) => item.order_id === order.order_id) ?? [];
  const canCancel =
    order.cancel_state === "none" &&
    order.send_state !== "not_sent" &&
    order.acceptance !== "rejected" &&
    order.termination !== "filled" &&
    order.termination !== "rejected" &&
    order.termination !== "remainder_cancelled" &&
    order.termination !== "not_sent";

  return (
    <div className="exec-detail-body">
      <div className="exec-detail-head">
        <div>
          <div className="exec-detail-kicker">本机原单</div>
          <h2>{plan ? `${plan.position.security.code} · ${sideText(plan.side)}` : "原单状态"}</h2>
          <p>
            <IdText value={order.order_id} length={12} label="原单 ID" />
          </p>
        </div>
        <StatusPill tone={orderTone(order)}>{orderSummary(order)}</StatusPill>
      </div>

      <div className="exec-detail-price">
        {plan ? (
          <>
            <span>限价</span>
            <b>{formatPrice(plan.limit_price)}</b>
            <span>计划股数</span>
            <b>{formatShares(plan.shares)}</b>
            <span>计划</span>
            <b>{shortId(plan.plan_id, 10)}</b>
          </>
        ) : (
          <>
            <span>计划</span>
            <b>{shortId(order.plan_id, 14)}</b>
          </>
        )}
      </div>

      {order.reconciliation === "needs_evidence" ? (
        <Notice tone="warning" title="缺少成交证据">
          余量预占继续保留；查询或本地原单状态不能被当作已撤单或已成交的证明。
        </Notice>
      ) : null}
      {(order.acceptance === "unknown" || order.termination === "unknown") &&
      order.send_state !== "not_sent" ? (
        <Notice tone="warning" title="结果未知">
          不要重复提交；先重新查询或追加可追查证据，再判断预占是否释放。
        </Notice>
      ) : null}
      {order.cancel_state === "requested" || order.cancel_state === "unknown" ? (
        <Notice tone="warning" title="撤单尚未确认">
          申请撤单不等于已撤；预占在证据确认成交或撤销前继续保留。
        </Notice>
      ) : null}

      <div className="exec-detail-section">
        <Kv
          items={[
            ["券商原单号", order.external_order_id ?? "—"],
            ["发送", SEND_STATE_LABELS[order.send_state]],
            ["受理", ACCEPTANCE_LABELS[order.acceptance]],
            ["终结", TERMINATION_LABELS[order.termination]],
            ["撤单", CANCEL_LABELS[order.cancel_state]],
            ["成交股数", formatShares(order.filled_shares)],
            ["成交金额", formatMoney(order.filled_amount)],
            ["计算费用", formatMoney(order.calculated_fee)],
            [
              "核对",
              <StatusPill tone={reconciliationTone(order.reconciliation)}>
                {RECONCILIATION_LABELS[order.reconciliation]}
              </StatusPill>,
            ],
          ]}
        />
      </div>

      {queryError ? (
        <ErrorState error={queryError}>
          <Button size="sm" onClick={onClearQueryError}>
            关闭
          </Button>
        </ErrorState>
      ) : null}
      {cancelError ? (
        <ErrorState error={cancelError}>
          <Button size="sm" onClick={onClearCancelError}>
            关闭
          </Button>
        </ErrorState>
      ) : null}

      <div className="exec-detail-actions">
        <Button icon="refresh" onClick={onQuery} loading={queryPending} disabled={queryPending}>
          查询状态
        </Button>
        {canCancel ? (
          <Button variant="danger" icon="xCircle" onClick={onCancel} disabled={cancelPending}>
            申请撤单
          </Button>
        ) : null}
        <Button icon="plus" onClick={onEvidence}>
          追加证据
        </Button>
        <Button onClick={onClose}>关闭</Button>
      </div>

      <div className="exec-detail-section">
        <div className="section-title">
          <span>已入账成交</span>
          <span className="count-badge">{orderFills.length}</span>
        </div>
        {fills.status === "loading" && !fills.data ? (
          <TableSkeleton rows={2} columns={3} />
        ) : fills.error && !fills.data ? (
          <ErrorState error={fills.error} onRetry={fills.reload} />
        ) : fills.refreshing && orderFills.length === 0 ? (
          <TableSkeleton rows={2} columns={3} />
        ) : orderFills.length === 0 ? (
          <div className="small muted">尚未有已入账成交。</div>
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th className="num">股数</th>
                  <th className="num">金额</th>
                  <th>交易日</th>
                </tr>
              </thead>
              <tbody>
                {orderFills.map((fill) => (
                  <tr key={fill.fill_id}>
                    <td className="num">{formatShares(fill.shares)}</td>
                    <td className="num">{formatMoney(fill.amount)}</td>
                    <td>{fill.trading_date}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </div>

      <div className="exec-detail-section">
        <div className="section-title">
          <span>核对证据</span>
          <span className="count-badge">{orderEvidence.length}</span>
        </div>
        {evidence.status === "loading" && !evidence.data ? (
          <TableSkeleton rows={2} columns={3} />
        ) : evidence.error && !evidence.data ? (
          <ErrorState error={evidence.error} onRetry={evidence.reload} />
        ) : evidence.refreshing && orderEvidence.length === 0 ? (
          <TableSkeleton rows={2} columns={3} />
        ) : orderEvidence.length === 0 ? (
          <div className="small muted">尚未追加证据。</div>
        ) : (
          <div className="exec-evidence-list">
            {orderEvidence.map((item) => (
              <div className="exec-evidence-item" key={item.evidence_id}>
                <div>
                  <b>{EVIDENCE_FACT_LABELS[item.fact]}</b>
                  <span className="muted">{formatDateTime(item.observed_at)}</span>
                </div>
                <div className="small muted">
                  累计 {item.cumulative_shares ?? "—"} 股 · {item.source_reference}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
