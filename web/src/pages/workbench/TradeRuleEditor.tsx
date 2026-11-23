import type { TradeRule } from "../../api/types";
import { PRICING_LABELS } from "../../api/types";
import { Checkbox, Field, Select, TextInput } from "../../components/ui";
import { formGridClass, formStackClass } from "../../lib/styles";

export function TradeRuleEditor({
  rule,
  onChange,
}: {
  rule: TradeRule;
  onChange: (rule: TradeRule) => void;
}) {
  const pricing = rule.pricing;
  const setPricing = (patch: Partial<TradeRule["pricing"]>) => onChange({ ...rule, pricing: { ...pricing, ...patch } });

  return (
    <div className={formStackClass}>
      <div className={formGridClass}>
        <Field label="优先级" hint="数字越小越先分配">
          <TextInput
            type="number"
            min={0}
            step="1"
            value={rule.priority}
            onChange={(event) => onChange({ ...rule, priority: Number(event.currentTarget.value) })}
          />
        </Field>
        <Field label="确认方式">
          <Select
            value={rule.confirmation}
            onChange={(event) =>
              onChange({ ...rule, confirmation: event.currentTarget.value as TradeRule["confirmation"] })
            }
          >
            <option value="manual">人工确认</option>
            <option value="auto">自动确认</option>
          </Select>
        </Field>
      </div>

      <Field label="定价参考">
        <Select
          value={pricing.mode}
          onChange={(event) => setPricing({ mode: event.currentTarget.value as TradeRule["pricing"]["mode"] })}
        >
          {Object.entries(PRICING_LABELS).map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </Select>
      </Field>

      {pricing.mode === "bid" || pricing.mode === "ask" ? (
        <Field label="盘口档位">
          <Select
            value={pricing.rank ?? 1}
            onChange={(event) => setPricing({ rank: Number(event.currentTarget.value) })}
          >
            {[1, 2, 3, 4, 5].map((rank) => (
              <option key={rank} value={rank}>
                第 {rank} 档
              </option>
            ))}
          </Select>
        </Field>
      ) : null}

      {pricing.mode === "fixed" ? (
        <Field label="指定价格（元/股）">
          <TextInput
            type="number"
            step="0.01"
            min="0"
            value={pricing.price ?? ""}
            onChange={(event) => setPricing({ price: event.currentTarget.value === "" ? null : event.currentTarget.value })}
          />
        </Field>
      ) : null}

      {pricing.mode !== "bid" && pricing.mode !== "ask" && pricing.mode !== "fixed" ? (
        <Field label="参考量偏移（%）" hint="5 表示在参考价上加 5%；不叠加滑点">
          <TextInput
            type="number"
            step="0.01"
            value={pricing.offset_pct}
            onChange={(event) => setPricing({ offset_pct: event.currentTarget.value })}
          />
        </Field>
      ) : null}

      <div className="flex flex-col gap-1.5">
        <Checkbox
          label="允许开盘集合竞价"
          checked={rule.opening_auction}
          onChange={(checked) => onChange({ ...rule, opening_auction: checked })}
        />
        <Checkbox
          label="允许收盘集合竞价"
          checked={rule.closing_auction}
          onChange={(checked) => onChange({ ...rule, closing_auction: checked })}
        />
        <Checkbox
          label="允许预提交"
          checked={rule.pre_submit}
          onChange={(checked) => onChange({ ...rule, pre_submit: checked })}
        />
      </div>

      <div className="text-micro text-muted">
        自动确认仍受提交授权与轮次门禁约束；人工确认只针对生成后的固定计划，不改价、不改量。
      </div>
    </div>
  );
}
