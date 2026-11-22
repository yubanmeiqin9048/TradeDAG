import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { useUnsavedGuard } from "../../lib/guard";
import type { FeeRule, FeeRuleInput } from "../../api/types";
import { useAsync, useCommand } from "../../lib/useAsync";
import { errorCode } from "../../lib/format";
import {
  Button,
  ErrorState,
  Field,
  Kv,
  Notice,
  TextInput,
  useToast,
} from "../../components/ui";

type FeeForm = {
  commission_rate: string;
  minimum_commission: string;
  buy_tax_rate: string;
  sell_tax_rate: string;
};

const EMPTY_FORM: FeeForm = {
  commission_rate: "",
  minimum_commission: "",
  buy_tax_rate: "",
  sell_tax_rate: "",
};

const numeric = (value: string): number | null => {
  if (value.trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

export function FeePanel() {
  const toast = useToast();
  const fee = useAsync<FeeRule>(() => api.account.feeRule(), []);
  const save = useCommand();
  const [form, setForm] = useState<FeeForm>(EMPTY_FORM);
  const [dirty, setDirty] = useState(false);

  const missing = errorCode(fee.error) === "missing_input";

  useUnsavedGuard(dirty, "费用规则有未保存修改；离开会丢失输入。");

  useEffect(() => {
    if (fee.data) {
      setForm({
        commission_rate: fee.data.commission_rate,
        minimum_commission: fee.data.minimum_commission,
        buy_tax_rate: fee.data.buy_tax_rate,
        sell_tax_rate: fee.data.sell_tax_rate,
      });
      setDirty(false);
      return;
    }
    if (missing) {
      setForm(EMPTY_FORM);
      setDirty(false);
    }
  }, [fee.data, missing]);

  const update = (key: keyof FeeForm, value: string) => {
    setForm((current) => ({ ...current, [key]: value }));
    setDirty(true);
  };

  const valid = (Object.keys(EMPTY_FORM) as Array<keyof FeeForm>).every(
    (key) => numeric(form[key]) !== null && (numeric(form[key]) ?? -1) >= 0,
  );

  const saveRule = async () => {
    if (!valid) return;
    const body: FeeRuleInput = {
      commission_rate: form.commission_rate,
      minimum_commission: form.minimum_commission,
      buy_tax_rate: form.buy_tax_rate,
      sell_tax_rate: form.sell_tax_rate,
    };
    const result = await save.run(() => api.account.setFeeRule(body));
    if (result.ok) {
      setForm({
        commission_rate: result.value.commission_rate,
        minimum_commission: result.value.minimum_commission,
        buy_tax_rate: result.value.buy_tax_rate,
        sell_tax_rate: result.value.sell_tax_rate,
      });
      setDirty(false);
      fee.reload();
      toast.push({ tone: "success", title: "费用规则已保存", description: "新计划将按当前规则估算。" });
    }
  };

  if (fee.status === "loading" && !fee.data) {
    return (
      <div className="fee-panel">
        <div className="formula-loading">读取费用规则…</div>
      </div>
    );
  }

  if (fee.error && !fee.data && !missing) {
    return <ErrorState error={fee.error} onRetry={fee.reload} />;
  }

  return (
    <div className="fee-panel">
      <div className="account-head">
        <div>
          <h2>费用规则</h2>
          <p>费率按成交额比例表达；同一原单累计计算，最低佣金按元，分位四舍五入。</p>
        </div>
        <Button icon="refresh" onClick={fee.reload} loading={fee.refreshing}>
          刷新规则
        </Button>
      </div>

      {missing ? (
        <Notice tone="info" title="尚未配置费用规则">
          计划生成需要费率；填写后保存。没有规则时买入节点仍会阻断，不会按零费用静默继续。
        </Notice>
      ) : null}

      <div className="fee-layout">
        <div className="panel">
          <div className="panel-head">
            <div className="panel-title">
              <h2>当前规则</h2>
              <p>{dirty ? "有未保存修改" : fee.data ? "已保存，用于新计划估算" : "尚未配置"}</p>
            </div>
          </div>
          <div className="panel-body">
            <div className="form-grid">
              <Field label="佣金费率" hint="0.001 = 千分之一；按成交额比例。">
                <TextInput
                  type="number"
                  min={0}
                  step="0.0001"
                  placeholder="如 0.0003"
                  value={form.commission_rate}
                  onChange={(event) => update("commission_rate", event.currentTarget.value)}
                />
              </Field>
              <Field label="最低佣金（元）" hint="同一原单累计佣金低于此值时按此值计。">
                <TextInput
                  type="number"
                  min={0}
                  step="0.01"
                  placeholder="如 5"
                  value={form.minimum_commission}
                  onChange={(event) => update("minimum_commission", event.currentTarget.value)}
                />
              </Field>
            </div>
            <div className="form-grid">
              <Field label="买入税费率" hint="0.001 = 千分之一；按买入成交额计。">
                <TextInput
                  type="number"
                  min={0}
                  step="0.0001"
                  placeholder="如 0"
                  value={form.buy_tax_rate}
                  onChange={(event) => update("buy_tax_rate", event.currentTarget.value)}
                />
              </Field>
              <Field label="卖出税费率" hint="0.001 = 千分之一；按卖出成交额计。">
                <TextInput
                  type="number"
                  min={0}
                  step="0.0001"
                  placeholder="如 0.001"
                  value={form.sell_tax_rate}
                  onChange={(event) => update("sell_tax_rate", event.currentTarget.value)}
                />
              </Field>
            </div>
            <div className="field-hint fee-hint">
              费率与最低佣金只影响未来计划的估算和本地计算；历史计划保留生成时的费用快照，核对证据不接受费用补证。
            </div>

            {save.error ? (
              <div className="formula-errors">
                <ErrorState error={save.error}>
                  <Button size="sm" onClick={save.clear}>
                    关闭
                  </Button>
                </ErrorState>
              </div>
            ) : null}

            <div className="fee-actions">
              <Button
                variant="primary"
                icon="save"
                onClick={saveRule}
                loading={save.pending}
                disabled={!dirty || !valid || save.pending}
              >
                保存规则
              </Button>
              {dirty && !valid ? (
                <span className="field-error">四项都必须填写且为非负数；未知时不要保存。</span>
              ) : null}
            </div>
          </div>
        </div>

        <aside className="panel fee-summary">
          <div className="panel-head">
            <div className="panel-title">
              <h2>生效口径</h2>
              <p>计划确认时固定，不在执行中改价或补费。</p>
            </div>
          </div>
          <div className="panel-body">
            {fee.data ? (
              <>
                <Kv
                  items={[
                    ["佣金费率", fee.data.commission_rate],
                    ["最低佣金", `${fee.data.minimum_commission} 元`],
                    ["买入税费率", fee.data.buy_tax_rate],
                    ["卖出税费率", fee.data.sell_tax_rate],
                  ]}
                />
                <div className="field-hint fee-hint">
                  四个值均按成交额比例或元表达；同一原单累计佣金与税费，按分位四舍五入。
                </div>
              </>
            ) : (
              <div className="small muted">尚无已保存的费用规则。</div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
