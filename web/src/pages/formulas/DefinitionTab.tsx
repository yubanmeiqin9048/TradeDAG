import type { FormulaDefinition, FormulaOutput, FormulaParameter } from "../../api/types";
import { FormulaEditor, type FormulaTextProblem } from "../../components/FormulaEditor";
import { Button, Field, IconButton, Notice, Select, TextInput, cx } from "../../components/ui";
import { fieldClass, fieldHintClass, fieldLabelClass, sectionTitleClass } from "../../lib/styles";

const numberValue = (raw: string): number => {
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : 0;
};

// 参数/输出两组的列宽顺序必须一致；窄屏下收紧列宽并缩小间距。
const PARAM_GRID =
  "grid grid-cols-[minmax(100px,1.2fr)_96px_90px_80px_80px_30px] items-center gap-2 " +
  "max-[1199px]:grid-cols-[minmax(80px,1fr)_86px_76px_68px_68px_28px] max-[1199px]:gap-1.5";
const OUTPUT_GRID =
  "grid grid-cols-[minmax(120px,1fr)_130px_30px] items-center gap-2 " +
  "max-[1199px]:grid-cols-[minmax(100px,1fr)_110px_28px] max-[1199px]:gap-1.5";
// 行内输入沿用紧凑高度与字号，避免撑开列宽。
const GRID_INPUT = "[&_input]:h-7 [&_input]:text-meta [&_select]:h-7 [&_select]:text-meta";
const GRID_HEAD = "px-0.5 pb-[5px] text-micro font-semibold tracking-[0.02em] text-muted";

export function DefinitionTab({
  draft,
  onChange,
  problem,
}: {
  draft: FormulaDefinition;
  onChange: (next: FormulaDefinition) => void;
  /** 最近一次校验或保存返回的公式文本问题，带行列时在编辑器中定位 */
  problem?: FormulaTextProblem | null;
}) {
  const update = (patch: Partial<FormulaDefinition>) => onChange({ ...draft, ...patch });

  const updateParameter = (index: number, patch: Partial<FormulaParameter>) => {
    update({
      parameters: draft.parameters.map((parameter, position) =>
        position === index ? { ...parameter, ...patch } : parameter,
      ),
    });
  };

  const updateOutput = (index: number, patch: Partial<FormulaOutput>) => {
    update({
      outputs: draft.outputs.map((output, position) =>
        position === index ? { ...output, ...patch } : output,
      ),
    });
  };

  return (
    <>
      {draft.archived ? (
        <Notice tone="muted" title="公式已归档" icon="lock">
          归档定义不再参与新编辑；已保存修订中的引用仍按轮次快照读取。当前没有取消归档接口。
        </Notice>
      ) : null}

      <fieldset className="m-0 min-w-0 border-0 p-0" disabled={draft.archived}>
        <Field
          label="名称"
          hint="展示在公式选择器和节点检查器中；改名不改变 formula_id。"
          className="mb-3"
        >
          <TextInput
            value={draft.name}
            maxLength={120}
            onChange={(event) => update({ name: event.currentTarget.value })}
          />
        </Field>

        {/* 编辑器内含补全列表，不放进 Field 的 label 中，避免点击候选时触发 label 激活。 */}
        <div className={cx(fieldClass, "mt-[18px] mb-3")}>
          <span className={fieldLabelClass}>公式文本</span>
          <FormulaEditor
            value={draft.text}
            onChange={(text) => update({ text })}
            parameters={draft.parameters.map((parameter) => parameter.name)}
            problem={problem}
            disabled={draft.archived}
            ariaLabel="公式文本"
          />
          <span className={fieldHintClass}>
            每个输出一行，形如 名称:表达式;；中间变量使用 := 赋值，{"{…}"} 为注释。保存、校验和试算都以服务端公式引擎为准。
          </span>
        </div>

        <div className="mt-[18px]">
          <div className={sectionTitleClass}>
            <span>参数</span>
            <Button
              size="sm"
              icon="plus"
              onClick={() =>
                update({
                  parameters: [
                    ...draft.parameters,
                    {
                      name: `P${draft.parameters.length + 1}`,
                      kind: "integer",
                      default: 1,
                      minimum: 1,
                      maximum: 1000,
                    },
                  ],
                })
              }
            >
              添加参数
            </Button>
          </div>
          {draft.parameters.length === 0 ? (
            <div className="text-meta text-muted">没有参数；公式文本可直接使用常量。</div>
          ) : (
            <>
              <div className={cx(PARAM_GRID, GRID_HEAD)} aria-hidden="true">
                <span>名称</span>
                <span>类型</span>
                <span>默认</span>
                <span>最小</span>
                <span>最大</span>
                <span />
              </div>
              {draft.parameters.map((parameter, index) => (
                <div
                  className={cx(PARAM_GRID, GRID_INPUT, index > 0 && "mt-[5px]")}
                  key={index}
                >
                  <TextInput
                    value={parameter.name}
                    aria-label={`参数 ${index + 1} 名称`}
                    onChange={(event) => updateParameter(index, { name: event.currentTarget.value })}
                  />
                  <Select
                    value={parameter.kind}
                    aria-label={`参数 ${index + 1} 类型`}
                    onChange={(event) =>
                      updateParameter(index, {
                        kind: event.currentTarget.value as FormulaParameter["kind"],
                      })
                    }
                  >
                    <option value="integer">整数</option>
                    <option value="number">数值</option>
                  </Select>
                  <TextInput
                    type="number"
                    step="any"
                    value={parameter.default}
                    aria-label={`参数 ${index + 1} 默认值`}
                    onChange={(event) =>
                      updateParameter(index, { default: numberValue(event.currentTarget.value) })
                    }
                  />
                  <TextInput
                    type="number"
                    step="any"
                    value={parameter.minimum}
                    aria-label={`参数 ${index + 1} 最小值`}
                    onChange={(event) =>
                      updateParameter(index, { minimum: numberValue(event.currentTarget.value) })
                    }
                  />
                  <TextInput
                    type="number"
                    step="any"
                    value={parameter.maximum}
                    aria-label={`参数 ${index + 1} 最大值`}
                    onChange={(event) =>
                      updateParameter(index, { maximum: numberValue(event.currentTarget.value) })
                    }
                  />
                  <IconButton
                    icon="trash"
                    label={`删除参数 ${parameter.name || index + 1}`}
                    size={14}
                    tone="danger"
                    onClick={() =>
                      update({
                        parameters: draft.parameters.filter((_, position) => position !== index),
                      })
                    }
                  />
                </div>
              ))}
            </>
          )}
          <div className={cx(fieldHintClass, "mt-1.5")}>
            参数名区分大小写；默认值须落在最小值和最大值之间，名称不得重复。
          </div>
        </div>

        <div className="mt-[18px]">
          <div className={sectionTitleClass}>
            <span>输出</span>
            <Button
              size="sm"
              icon="plus"
              onClick={() =>
                update({
                  outputs: [
                    ...draft.outputs,
                    { name: `输出${draft.outputs.length + 1}`, kind: "number" },
                  ],
                })
              }
            >
              添加输出
            </Button>
          </div>
          {draft.outputs.length === 0 ? (
            <Notice tone="warning" title="至少需要一个输出">
              节点只能引用已声明的输出；保存和试算前请先声明输出名称与类型。
            </Notice>
          ) : (
            <>
              <div className={cx(OUTPUT_GRID, GRID_HEAD)} aria-hidden="true">
                <span>名称</span>
                <span>类型</span>
                <span />
              </div>
              {draft.outputs.map((output, index) => (
                <div
                  className={cx(OUTPUT_GRID, GRID_INPUT, index > 0 && "mt-[5px]")}
                  key={index}
                >
                  <TextInput
                    value={output.name}
                    aria-label={`输出 ${index + 1} 名称`}
                    onChange={(event) => updateOutput(index, { name: event.currentTarget.value })}
                  />
                  <Select
                    value={output.kind}
                    aria-label={`输出 ${index + 1} 类型`}
                    onChange={(event) =>
                      updateOutput(index, {
                        kind: event.currentTarget.value as FormulaOutput["kind"],
                      })
                    }
                  >
                    <option value="number">数值</option>
                    <option value="signal">信号</option>
                  </Select>
                  <IconButton
                    icon="trash"
                    label={`删除输出 ${output.name || index + 1}`}
                    size={14}
                    tone="danger"
                    onClick={() =>
                      update({ outputs: draft.outputs.filter((_, position) => position !== index) })
                    }
                  />
                </div>
              ))}
            </>
          )}
          <div className={cx(fieldHintClass, "mt-1.5")}>
            信号输出只取 0 或 1；筛选条件可直接引用数值输出或信号输出。
          </div>
        </div>

        <details
          className={cx(
            "mt-[18px] border-t border-line pt-1.5",
            "[&_summary]:cursor-pointer [&_summary]:text-micro [&_summary]:text-muted",
          )}
        >
          <summary>标识与保存语义</summary>
          <div className="mt-2 text-meta leading-[1.6] text-muted [&_code]:font-code [&_code]:text-ink-2 [&_p]:mt-1">
            <div>
              公式 ID <code>{draft.formula_id}</code>
            </div>
            <p>
              保存是原地更新当前唯一定义；历史轮次按快照读取，不会因改名或改参而回算。归档不会删除已有引用。
            </p>
          </div>
        </details>
      </fieldset>
    </>
  );
}
