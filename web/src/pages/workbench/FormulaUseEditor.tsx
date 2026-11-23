import type { FormulaDefinition, FormulaUse } from "../../api/types";
import { ADJUSTMENT_LABELS, PERIOD_LABELS } from "../../api/types";
import { Checkbox, Field, Select, TextInput } from "../../components/ui";
import { defaultFormulaUse } from "./helpers";
import { cx, formGridClass, formStackClass } from "../../lib/styles";

export function FormulaUseEditor({
  value,
  definitions,
  onChange,
}: {
  value: FormulaUse;
  definitions: FormulaDefinition[];
  onChange: (value: FormulaUse) => void;
}) {
  const definition = definitions.find((entry) => entry.formula_id === value.formula_id);
  const knownFormula = Boolean(definition);

  const chooseFormula = (formulaId: string) => {
    const found = definitions.find((entry) => entry.formula_id === formulaId);
    if (found) {
      onChange(defaultFormulaUse(found));
      return;
    }
    onChange({ ...value, formula_id: formulaId });
  };

  return (
    <div className={formStackClass}>
      <Field label="公式">
        <Select value={value.formula_id} onChange={(event) => chooseFormula(event.currentTarget.value)}>
          <option value="">选择公式</option>
          {definitions.map((entry) => (
            <option key={entry.formula_id} value={entry.formula_id}>
              {entry.name}
            </option>
          ))}
          {value.formula_id && !knownFormula ? (
            <option value={value.formula_id}>{value.formula_id}（不在当前列表）</option>
          ) : null}
        </Select>
      </Field>

      {!definition && value.formula_id ? (
        <div className="text-micro text-muted">该公式未出现在公式库列表中；保存时仍会由服务端校验引用。</div>
      ) : null}

      <div className={formGridClass}>
        <Field label="选定输出">
          <Select
            value={value.output}
            onChange={(event) => onChange({ ...value, output: event.currentTarget.value })}
          >
            <option value="">选择输出</option>
            {definition?.outputs.map((output) => (
              <option key={output.name} value={output.name}>
                {output.name} · {output.kind === "signal" ? "信号" : "数值"}
              </option>
            ))}
            {value.output && !definition?.outputs.some((output) => output.name === value.output) ? (
              <option value={value.output}>{value.output}（当前保存）</option>
            ) : null}
          </Select>
        </Field>
        <Field label="周期">
          <Select
            value={value.inputs.period}
            onChange={(event) =>
              onChange({
                ...value,
                inputs: { ...value.inputs, period: event.currentTarget.value as FormulaUse["inputs"]["period"] },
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
      </div>

      {definition && definition.parameters.length > 0 ? (
        <div className={formGridClass}>
          {definition.parameters.map((parameter) => (
            <Field key={parameter.name} label={`${parameter.name}（${parameter.kind === "integer" ? "整数" : "数值"}）`}>
              <TextInput
                type="number"
                step={parameter.kind === "integer" ? "1" : "any"}
                min={parameter.minimum}
                max={parameter.maximum}
                value={value.parameters[parameter.name] ?? parameter.default}
                onChange={(event) =>
                  onChange({
                    ...value,
                    parameters: {
                      ...value.parameters,
                      [parameter.name]: Number(event.currentTarget.value),
                    },
                  })
                }
              />
            </Field>
          ))}
        </div>
      ) : null}

      <details className="border-t border-line pt-1.5 [&>summary]:cursor-pointer [&>summary]:text-micro [&>summary]:text-muted">
          <summary>输入口径</summary>
          <div className={cx(formGridClass, "mt-2")}>
            <Field label="复权">
              <Select
                value={value.inputs.adjustment}
                onChange={(event) =>
                  onChange({
                    ...value,
                    inputs: {
                      ...value.inputs,
                      adjustment: event.currentTarget.value as FormulaUse["inputs"]["adjustment"],
                    },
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
            <Field label="历史窗口（根）">
              <TextInput
                type="number"
                min={1}
                step="1"
                value={value.inputs.window}
                onChange={(event) =>
                  onChange({
                    ...value,
                    inputs: { ...value.inputs, window: Number(event.currentTarget.value) },
                  })
                }
              />
            </Field>
          </div>
          <div style={{ marginTop: 6 }}>
            <Checkbox
              label="允许进行中 K 线"
              checked={value.inputs.include_in_progress}
              onChange={(checked) =>
                onChange({ ...value, inputs: { ...value.inputs, include_in_progress: checked } })
              }
            />
          </div>
        </details>
    </div>
  );
}
