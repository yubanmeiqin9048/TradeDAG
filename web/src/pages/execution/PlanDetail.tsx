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
  cx,
} from "../../components/ui";
import {
  formatDateTime,
  formatMoney,
  formatPrice,
  formatShares,
  shortId,
  sideText,
} from "../../lib/format";
import { fieldHintClass, sectionTitleClass } from "../../lib/styles";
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
    <div className="min-w-0 p-3.5">
      <div className="flex items-start justify-between gap-2.5">
        <div>
          <div className="text-micro tracking-[0.08em] text-muted">固定计划</div>
          <h2 className="mt-0.5 text-[18px] font-semibold tracking-[-0.02em]">
            {plan.position.security.code} · {sideText(plan.side)}
          </h2>
          <p className="mt-[3px] flex flex-wrap items-center gap-1 text-micro text-muted">
            {unitName ? `${unitName} · ` : ""}
            <IdText value={plan.plan_id} length={12} label="计划 ID" />
          </p>
        </div>
        <StatusPill tone={planTone(plan.status)}>{planText(plan.status)}</StatusPill>
      </div>

      <div className="mt-3 flex flex-wrap items-baseline gap-x-2.5 gap-y-1.5 rounded-md border border-line bg-panel-subtle px-3 py-2.5">
        <span className="text-micro text-muted">限价</span>
        <b className="font-num text-base font-semibold tabular-nums">{formatPrice(plan.limit_price)}</b>
        <span className="text-micro text-muted">股数</span>
        <b className="font-num text-base font-semibold tabular-nums">{formatShares(plan.shares)}</b>
        <span className="text-micro text-muted">预估费用</span>
        <b className="font-num text-base font-semibold tabular-nums">{formatMoney(plan.estimated_fee)}</b>
      </div>

      {plan.status === "invalid" && plan.reason ? (
        <Notice className="mt-3" tone="warning" title="计划已失效">
          {plan.reason}
        </Notice>
      ) : null}
      {plan.status === "authorized" ? (
        <Notice className="mt-3" tone="info" title="计划已授权">
          自动提交仍受截止时点约束；本页不重复提交，原单状态以执行记录为准。
        </Notice>
      ) : null}

      <div className="mt-4">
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

      <div className="mt-4">
        <div className={sectionTitleClass}>费用快照</div>
        <div className="text-micro leading-[1.6] text-muted">
          佣金 {plan.fee_rule.commission_rate} · 最低 {formatMoney(plan.fee_rule.minimum_commission)} ·
          买入税 {plan.fee_rule.buy_tax_rate} · 卖出税 {plan.fee_rule.sell_tax_rate}
        </div>
      </div>

      {commandError ? (
        <ErrorState className="mt-3" error={commandError}>
          <Button size="sm" onClick={onClearError}>
            关闭
          </Button>
        </ErrorState>
      ) : null}

      <div className="mt-3.5 flex flex-wrap items-center gap-2">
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
        <div className={cx(fieldHintClass, "mt-2")}>
          确认后按固定价格、股数与主节点提交；不接受确认时改价、缩量或改主节点。
        </div>
      ) : null}
    </div>
  );
}
