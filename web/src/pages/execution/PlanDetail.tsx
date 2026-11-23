import type { Plan } from "../../api/types";
import {
  Button,
  EmptyState,
  ErrorState,
  IdText,
  Kv,
  Notice,
  StatusPill,
  TableSkeleton,
} from "../../components/ui";
import {
  formatDateTime,
  formatMoney,
  formatPrice,
  formatShares,
  shortId,
  sideText,
} from "../../lib/format";
import { planText, planTone, ruleText } from "../workbench/helpers";

export function PlanDetail({
  plan,
  unitName,
  loading,
  error,
  onRetry,
  onClose,
  onRequestConfirm,
  onOpenOrder,
  openOrderPending = false,
  pending,
  commandError,
  onClearError,
}: {
  plan: Plan | undefined;
  unitName: string | undefined;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  onClose: () => void;
  onRequestConfirm: () => void;
  onOpenOrder: () => void;
  /** 正在按计划查找原单 */
  openOrderPending?: boolean;
  pending: boolean;
  commandError: unknown;
  onClearError: () => void;
}) {
  if (loading && !plan) return <TableSkeleton rows={7} columns={2} />;
  if (error && !plan) return <ErrorState error={error} onRetry={onRetry} />;
  if (!plan) {
    return (
      <EmptyState
        icon="execution"
        title="没有找到这张计划"
        description="它可能已超出当前历史范围；从计划列表重新选择。"
      />
    );
  }

  const confirmable = plan.status === "pending";
  const submitted = plan.status === "submitted";

  return (
    <div className="exec-detail-body">
      <div className="exec-detail-head">
        <div>
          <div className="exec-detail-kicker">固定计划</div>
          <h2>
            {plan.position.security.code} · {sideText(plan.side)}
          </h2>
          <p>
            {unitName ? `${unitName} · ` : ""}
            <IdText value={plan.plan_id} length={12} label="计划 ID" />
          </p>
        </div>
        <StatusPill tone={planTone(plan.status)}>{planText(plan.status)}</StatusPill>
      </div>

      <div className="exec-detail-price">
        <span>限价</span>
        <b>{formatPrice(plan.limit_price)}</b>
        <span>股数</span>
        <b>{formatShares(plan.shares)}</b>
        <span>预估费用</span>
        <b>{formatMoney(plan.estimated_fee)}</b>
      </div>

      {plan.status === "invalid" && plan.reason ? (
        <Notice tone="warning" title="计划已失效">
          {plan.reason}
        </Notice>
      ) : null}
      {plan.status === "authorized" ? (
        <Notice tone="info" title="计划已授权">
          自动提交仍受截止时点约束；本页不重复提交，原单状态以执行记录为准。
        </Notice>
      ) : null}

      <div className="exec-detail-section">
        <Kv
          items={[
            ["批次", shortId(plan.batch_id, 12)],
            ["主节点", plan.main_node_id],
            ["意图", `${plan.intent_ids.length} 条`],
            ["输入", `${plan.input_ids.length} 个`],
            ["截止", formatDateTime(plan.deadline)],
            ["交易规则", ruleText(plan)],
            ["竞价", [
              plan.rule.opening_auction ? "开盘" : null,
              plan.rule.closing_auction ? "收盘" : null,
            ].filter(Boolean).join(" / ") || "不允许"],
            ["预提交", plan.rule.pre_submit ? "允许" : "不允许"],
          ]}
        />
      </div>

      <div className="exec-detail-section">
        <div className="section-title">费用快照</div>
        <div className="exec-fee-line">
          佣金 {plan.fee_rule.commission_rate} · 最低 {formatMoney(plan.fee_rule.minimum_commission)} ·
          买入税 {plan.fee_rule.buy_tax_rate} · 卖出税 {plan.fee_rule.sell_tax_rate}
        </div>
      </div>

      {commandError ? (
        <ErrorState error={commandError}>
          <Button size="sm" onClick={onClearError}>
            关闭
          </Button>
        </ErrorState>
      ) : null}

      <div className="exec-detail-actions">
        {confirmable ? (
          <Button variant="primary" icon="check" onClick={onRequestConfirm} loading={pending}>
            确认计划
          </Button>
        ) : null}
        {submitted ? (
          <Button icon="arrowRight" onClick={onOpenOrder} loading={openOrderPending}>
            查看原单
          </Button>
        ) : null}
        <Button onClick={onClose}>关闭</Button>
      </div>

      {confirmable ? (
        <div className="field-hint">
          确认后按固定价格、股数与主节点提交；不接受确认时改价、缩量或改主节点。
        </div>
      ) : null}
    </div>
  );
}
