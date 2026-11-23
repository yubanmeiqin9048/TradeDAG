import type { FormulaDefinition, InputSpec, TrialValue } from "../../api/types";
import { ADJUSTMENT_LABELS, PERIOD_LABELS } from "../../api/types";
import {
  Button,
  Checkbox,
  EmptyState,
  ErrorState,
  Field,
  Kv,
  Notice,
  Select,
  StatusPill,
  TableWrap,
  TextInput,
  cx,
} from "../../components/ui";
import { fieldClass, fieldHintClass, fieldLabelClass, formGridClass, sectionTitleClass, tableClass } from "../../lib/styles";
import { formatDateTime } from "../../lib/format";
import { formatParameters, formatTrialValue } from "./helpers";
import type { TrialController } from "./useTrial";

// 采集戳记表沿用通用表格，但行高与左右内边距更紧凑。
const STAMP_TABLE = cx(tableClass, "[&_th]:px-2 [&_td]:px-2 [&_td]:h-8 [&_td]:text-micro");

function TrialResult({ draft, value }: { draft: FormulaDefinition; value: TrialValue }) {
  const output = draft.outputs.find((entry) => entry.name === value.use.output);
  const signal = output?.kind === "signal";
  return (
    <div>
      <div className="rounded-md border border-line bg-panel-subtle p-4">
        <div className="text-micro text-muted">输出 · {value.use.output}</div>
        <div className="mt-1 font-num text-[32px] leading-[1.15] font-semibold tracking-[-0.01em] [overflow-wrap:anywhere]">
          {formatTrialValue(value.value)}
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <StatusPill tone={signal ? (value.value === 1 ? "success" : "neutral") : "info"}>
            {signal ? (value.value === 1 ? "信号成立" : "信号不成立") : "数值结果"}
          </StatusPill>
          <span className="text-meta text-muted">单对象试算，不代表整轮结果</span>
        </div>
      </div>

      <div className="mt-4">
        <Kv
          items={[
            ["周期", PERIOD_LABELS[value.use.inputs.period]],
            ["复权", ADJUSTMENT_LABELS[value.use.inputs.adjustment]],
            ["窗口", `${value.use.inputs.window} 根`],
            ["进行中 K 线", value.use.inputs.include_in_progress ? "包含" : "不包含"],
            ["参数", formatParameters(value.use.parameters)],
          ]}
        />
      </div>

      <div className="mt-[18px]">
        <div className={sectionTitleClass}>采集依据</div>
        {value.inputs.length === 0 ? (
          <div className="text-meta text-muted">本次试算没有返回采集戳记。</div>
        ) : (
          <TableWrap className="rounded-md border border-line">
            <table className={STAMP_TABLE}>
              <thead>
                <tr>
                  <th>输入</th>
                  <th>接收时间</th>
                  <th>来源时间</th>
                  <th>交易日</th>
                  <th>来源</th>
                </tr>
              </thead>
              <tbody>
                {value.inputs.map((stamp) => (
                  <tr key={stamp.input_id}>
                    <td>
                      <code className="font-code">{stamp.input_id}</code>
                    </td>
                    <td>{formatDateTime(stamp.received_at)}</td>
                    <td>{stamp.source_time ?? "—"}</td>
                    <td>{stamp.trading_date}</td>
                    <td title={stamp.source}>{stamp.source}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </div>

      <div className={cx(fieldHintClass, "mt-2.5")}>
        结果对应上一次试算使用的定义、参数与标的；修改口径或公式后请重新试算。
      </div>
    </div>
  );
}

export function TrialTab({ draft, trial }: { draft: FormulaDefinition; trial: TrialController }) {
  const availableUnits = trial.units.data?.items.filter((unit) => !unit.archived) ?? [];
  const blockedHint = draft.archived
    ? "已归档公式不可试算。"
    : draft.outputs.length === 0
      ? "先在定义页声明至少一个输出。"
      : !trial.codeOk
        ? "证券代码须为六位数字。"
        : trial.subjectMode === "position" && !trial.unitId
          ? "持仓上下文需要选择一个可用交易单元。"
          : null;

  return (
    <div className="grid grid-cols-[330px_minmax(0,1fr)] items-start gap-5 max-[1199px]:grid-cols-1">
      <div
        className={cx(
          "flex min-w-0 flex-col gap-2.5 border-r border-line pr-[18px]",
          "max-[1199px]:border-r-0 max-[1199px]:border-b max-[1199px]:pb-4 max-[1199px]:pr-0",
        )}
      >
        <div className={sectionTitleClass}>试算口径</div>

        <Field label="选定输出" hint="输出必须已在定义中声明；信号输出为 0 或 1。">
          <Select
            value={trial.outputName}
            disabled={draft.outputs.length === 0}
            onChange={(event) => trial.setOutputName(event.currentTarget.value)}
          >
            {draft.outputs.length === 0 ? <option value="">没有输出</option> : null}
            {draft.outputs.map((output) => (
              <option key={output.name} value={output.name}>
                {output.name} · {output.kind === "signal" ? "信号" : "数值"}
              </option>
            ))}
          </Select>
        </Field>

        <div className={formGridClass}>
          <Field label="标的">
            <Select
              value={trial.subjectMode}
              onChange={(event) =>
                trial.setSubjectMode(event.currentTarget.value as "security" | "position")
              }
            >
              <option value="security">证券</option>
              <option value="position">持仓</option>
            </Select>
          </Field>
          <Field label="市场">
            <Select
              value={trial.market}
              onChange={(event) => trial.setMarket(event.currentTarget.value as "SH" | "SZ")}
            >
              <option value="SH">沪市</option>
              <option value="SZ">深市</option>
            </Select>
          </Field>
        </div>

        <div className={formGridClass}>
          <Field label="代码" hint="六位证券代码">
            <TextInput
              value={trial.code}
              maxLength={6}
              inputMode="numeric"
              placeholder="000001"
              onChange={(event) =>
                trial.setCode(event.currentTarget.value.replace(/\D/g, "").slice(0, 6))
              }
            />
          </Field>
          {trial.subjectMode === "position" ? (
            <Field label="交易单元">
              <Select
                value={trial.unitId}
                onChange={(event) => trial.setUnitId(event.currentTarget.value)}
              >
                <option value="">{trial.units.status === "loading" ? "载入中…" : "选择单元"}</option>
                {availableUnits.map((unit) => (
                  <option key={unit.unit_id} value={unit.unit_id}>
                    {unit.config.name}
                  </option>
                ))}
              </Select>
            </Field>
          ) : null}
        </div>

        {trial.subjectMode === "position" && trial.units.error ? (
          <Notice
            tone="warning"
            title="交易单元未读取"
            actions={
              <Button size="sm" onClick={trial.units.reload}>
                重试
              </Button>
            }
          >
            持仓上下文需要单元身份；也可以先切换为证券标的。
          </Notice>
        ) : null}
        {trial.subjectMode === "position" && trial.units.data && availableUnits.length === 0 ? (
          <Notice tone="warning" title="没有可用交易单元">
            先在「单元」页建立未归档单元，再试算持仓相关输出。
          </Notice>
        ) : null}

        <div className={formGridClass}>
          <Field label="周期">
            <Select
              value={trial.spec.period}
              onChange={(event) =>
                trial.setSpec({
                  ...trial.spec,
                  period: event.currentTarget.value as InputSpec["period"],
                })
              }
            >
              {Object.entries(PERIOD_LABELS).map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="复权">
            <Select
              value={trial.spec.adjustment}
              onChange={(event) =>
                trial.setSpec({
                  ...trial.spec,
                  adjustment: event.currentTarget.value as InputSpec["adjustment"],
                })
              }
            >
              {Object.entries(ADJUSTMENT_LABELS).map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
        </div>

        <div className={formGridClass}>
          <Field label="窗口（根）" hint="窗口须覆盖参数回看长度">
            <TextInput
              type="number"
              min={1}
              step="1"
              value={trial.spec.window}
              onChange={(event) =>
             
                trial.setSpec({
                  ...trial.spec,
                  window: Math.max(1, Math.round(Number(event.currentTarget.value) || 1)),
                })
              }
            />
          </Field>
          <div className={fieldClass}>
            <span className={fieldLabelClass}>进行中 K 线</span>
            <Checkbox
              label="包含当前未收盘 K 线"
              checked={trial.spec.include_in_progress}
              onChange={(checked) =>
                trial.setSpec({ ...trial.spec, include_in_progress: checked })
              }
            />
          </div>
        </div>

        {draft.parameters.length > 0 ? (
          <div>
            <div className={sectionTitleClass}>参数</div>
            <div className={formGridClass}>
              {draft.parameters.map((parameter) => (
                <Field
                  key={parameter.name}
                  label={parameter.name}
                  hint={`${parameter.kind === "integer" ? "整数" : "数值"} · ${parameter.minimum}–${parameter.maximum}`}
                >
                  <TextInput
                    type="number"
                    step={parameter.kind === "integer" ? "1" : "any"}
                    min={parameter.minimum}
                    max={parameter.maximum}
                    value={trial.parameterValues[parameter.name] ?? parameter.default}
                    onChange={(event) =>
                      trial.setParameterValues({
                        ...trial.parameterValues,
                        [parameter.name]: Number(event.currentTarget.value),
                      })
                    }
                  />
                </Field>
              ))}
            </div>
          </div>
        ) : null}

        <Button
          variant="primary"
          icon="play"
          onClick={trial.run}
          loading={trial.command.pending}
          disabled={trial.blocked || trial.command.pending}
        >
          试算一次
        </Button>
        {blockedHint ? <div className={fieldHintClass}>{blockedHint}</div> : null}
        <div className={fieldHintClass}>试算不产生轮次、计划或原单，也不写入账户账本。</div>
      </div>

      <div className="min-w-0">
        {trial.command.error ? (
          <ErrorState error={trial.command.error}>
            <Button size="sm" onClick={trial.command.clear}>
              关闭
            </Button>
          </ErrorState>
        ) : trial.value ? (
          <TrialResult draft={draft} value={trial.value} />
        ) : (
          <EmptyState
            icon="formula"
            title="尚未试算"
            description="选择输出和标的，运行一次单对象试算；结果只用于核对当前口径。"
          />
        )}
      </div>
    </div>
  );
}
