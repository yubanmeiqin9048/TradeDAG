import { useState } from "react";
import type {
  Condition,
  FormulaDefinition,
  Graph,
  GraphNode,
  NodeConfig,
  NodeResult,
  Run,
  Strategy,
  Unit,
} from "../../api/types";
import { OPERATOR_LABELS } from "../../api/types";
import { Button, Checkbox, EmptyState, Field, IconButton, IdText, Notice, Select, Tabs, TextInput, cx } from "../../components/ui";
import { deckInspectorClass, fieldHintClass, formGridClass, formStackClass, kvClass, kvRowClass, linkButtonClass, sideTitleClass, summaryCellClass } from "../../lib/styles";
import { formatDateTime, problemContext, shortId } from "../../lib/format";
import type { ProblemLike } from "../../api/client";
import { FormulaUseEditor } from "./FormulaUseEditor";
import { TradeRuleEditor } from "./TradeRuleEditor";
import {
  conditionText,
  defaultFormulaUse,
  nodeKindLabel,
  nodeTitle,
  resultText,
} from "./helpers";

// 检查器在 ≤1359px 变为右侧覆盖层；类名与 Workbench.tsx 的工作流概览检查器保持一致。

const CONFIG_SECTION = "flex flex-col gap-2";
const RULE_ROW = "flex flex-col gap-[7px] rounded-md border border-line bg-panel-subtle p-2";
const RULE_ROW_HEAD = "flex items-center justify-between gap-2 text-micro text-muted";
const RULE_GRID = "grid grid-cols-[1.2fr_0.9fr_0.8fr] gap-1.5";
const SUMMARY_CELL = cx(summaryCellClass, "[&_b]:mt-px [&_b]:block [&_b]:font-num [&_b]:text-[19px] [&_b]:font-semibold [&_b]:tabular-nums [&_b]:tracking-[-0.02em] [&_span]:block [&_span]:text-micro [&_span]:text-muted");

type Props = {
  node: GraphNode;
  graph: Graph;
  strategies: Strategy[];
  units: Unit[];
  formulas: FormulaDefinition[];
  result?: NodeResult;
  run?: Run | null;
  dirty: boolean;
  problem?: ProblemLike | null;
  onConfig: (config: NodeConfig) => void;
  onDelete: () => void;
  onRevert: () => void;
  onOpenMembers: () => void;
  onOpenRejected: () => void;
  onOpenSnapshot: (id: string) => void;
  onOpenFormulas: () => void;
  onClose: () => void;
};

export function NodeInspector({
  node,
  graph,
  strategies,
  units,
  formulas,
  result,
  run,
  dirty,
  problem,
  onConfig,
  onDelete,
  onRevert,
  onOpenMembers,
  onOpenRejected,
  onOpenSnapshot,
  onOpenFormulas,
  onClose,
}: Props) {
  const [tab, setTab] = useState("params");
  const config = node.config;
  const title = nodeTitle(node, strategies, units);
  const incoming = graph.edges
    .filter((edge) => edge.target_node_id === node.node_id)
    .map((edge) => graph.nodes.find((entry) => entry.node_id === edge.source_node_id))
    .filter((entry): entry is GraphNode => Boolean(entry));

  const updateCondition = (index: number, patch: Partial<Condition>) => {
    if (config.kind !== "filter") return;
    onConfig({
      ...config,
      conditions: config.conditions.map((condition, current) =>
        current === index ? { ...condition, ...patch } : condition,
      ),
    });
  };

  const removeCondition = (index: number) => {
    if (config.kind !== "filter") return;
    onConfig({ ...config, conditions: config.conditions.filter((_, current) => current !== index) });
  };

  const addCondition = () => {
    if (config.kind !== "filter") return;
    const value: Condition["value"] = formulas[0] ? defaultFormulaUse(formulas[0]) : "score";
    onConfig({
      ...config,
      conditions: [...config.conditions, { value, operator: "gt", threshold: 0, upper: null }],
    });
  };

  const addSortTerm = () => {
    if (config.kind !== "sort" || !formulas[0]) return;
    onConfig({
      ...config,
      terms: [
        ...config.terms,
        { use: defaultFormulaUse(formulas[0]), direction: "descending", weight: 1 },
      ],
    });
  };

  const parameters = () => {
    switch (config.kind) {
      case "source":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>来源</div>
            <Field label="外部策略">
              {strategies.length > 0 ? (
                <Select
                  value={config.strategy_id}
                  onChange={(event) => onConfig({ ...config, strategy_id: event.currentTarget.value })}
                >
                  <option value="">选择策略</option>
                  {strategies.map((strategy) => (
                    <option key={strategy.strategy_id} value={strategy.strategy_id}>
                      {strategy.name}
                    </option>
                  ))}
                </Select>
              ) : (
                <TextInput
                  value={config.strategy_id}
                  placeholder="策略 ID"
                  onChange={(event) => onConfig({ ...config, strategy_id: event.currentTarget.value })}
                />
              )}
            </Field>
            <div className={fieldHintClass}>
              {strategies.length > 0
                ? "只在所选外部策略的候选目录内读取；不把证券资料当作候选入口。"
                : "策略目录未读取或为空；可以先填写已知策略 ID，运行时会再次校验。"}
            </div>
            <div className={formGridClass}>
              <Field label="等待至（北京时间）" hint="留空表示一次读取">
                <TextInput
                  type="time"
                  value={config.wait_until ?? ""}
                  onChange={(event) =>
                    onConfig({ ...config, wait_until: event.currentTarget.value || null })
                  }
                />
              </Field>
              <Field label="轮询间隔（秒）">
                <TextInput
                  type="number"
                  min={1}
                  step="1"
                  value={config.poll_seconds}
                  onChange={(event) => onConfig({ ...config, poll_seconds: Number(event.currentTarget.value) })}
                />
              </Field>
            </div>
          </div>
        );
      case "positions":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>读取持仓</div>
            {units.length === 0 ? (
              <Notice tone="neutral" title="还没有交易单元">
                先在「单元」页创建单元并归属资产；持仓节点只读取所选单元。
              </Notice>
            ) : (
              <div className={formStackClass}>
                {units.map((unit) => (
                  <Checkbox
                    key={unit.unit_id}
                    label={
                      <>
                        {unit.config.name} <span className="text-meta text-muted">{shortId(unit.unit_id, 6)}</span>
                      </>
                    }
                    checked={config.unit_ids.includes(unit.unit_id)}
                    onChange={(checked) =>
                      onConfig({
                        ...config,
                        unit_ids: checked
                          ? [...config.unit_ids, unit.unit_id]
                          : config.unit_ids.filter((id) => id !== unit.unit_id),
                      })
                    }
                  />
                ))}
              </div>
            )}
            <div className={fieldHintClass}>不同单元的同股持仓分别保留，不合并。</div>
          </div>
        );
      case "filter":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>
              筛选条件
              <Button size="sm" icon="plus" onClick={addCondition}>
                添加
              </Button>
            </div>
            <Field label="组合方式">
              <Select
                value={config.combine}
                onChange={(event) =>
                  onConfig({ ...config, combine: event.currentTarget.value as "all" | "any" })
                }
              >
                <option value="all">全部满足（AND）</option>
                <option value="any">任一满足（OR）</option>
              </Select>
            </Field>
            {config.conditions.length === 0 ? (
              <Notice tone="warning" title="还没有条件">
                添加条件后，筛选节点才会缩小输入集合。公式条件需要先在
                <button type="button" className={cx(linkButtonClass, "inline-flex items-center")} onClick={onOpenFormulas}>
                  公式库
                </button>
                中保存定义。
              </Notice>
            ) : (
              <div className={formStackClass}>
                {config.conditions.map((condition, index) => {
                  const kind = typeof condition.value === "string" ? condition.value : "formula";
                  return (
                    <div className={RULE_ROW} key={index}>
                      <div className={RULE_ROW_HEAD}>
                        <span>条件 {index + 1}</span>
                        <IconButton icon="trash" label="删除条件" size={13} onClick={() => removeCondition(index)} />
                      </div>
                      <Field label="取值">
                        <Select
                          value={kind}
                          onChange={(event) => {
                            const next = event.currentTarget.value;
                            if (next === "formula") {
                              if (formulas[0]) updateCondition(index, { value: defaultFormulaUse(formulas[0]) });
                              return;
                            }
                            updateCondition(index, { value: next as "score" | "rank" });
                          }}
                        >
                          <option value="formula" disabled={formulas.length === 0}>
                            公式
                          </option>
                          <option value="score">最近排序评分</option>
                          <option value="rank">最近排序名次</option>
                        </Select>
                      </Field>
                      {kind === "formula" && typeof condition.value !== "string" ? (
                        <FormulaUseEditor
                          value={condition.value}
                          definitions={formulas}
                          onChange={(value) => updateCondition(index, { value })}
                        />
                      ) : null}
                      <div className={RULE_GRID}>
                        <Field label="条件">
                          <Select
                            value={condition.operator}
                            onChange={(event) =>
                              updateCondition(index, {
                                operator: event.currentTarget.value as Condition["operator"],
                              })
                            }
                          >
                            {Object.entries(OPERATOR_LABELS).map(([id, label]) => (
                              <option key={id} value={id}>
                                {label}
                              </option>
                            ))}
                          </Select>
                        </Field>
                        <Field label="阈值">
                          <TextInput
                            type="number"
                            step="any"
                            value={condition.threshold}
                            onChange={(event) =>
                              updateCondition(index, { threshold: Number(event.currentTarget.value) })
                            }
                          />
                        </Field>
                        {condition.operator === "between" ? (
                          <Field label="上界">
                            <TextInput
                              type="number"
                              step="any"
                              value={condition.upper ?? ""}
                              onChange={(event) =>
                                updateCondition(index, {
                                  upper: event.currentTarget.value === "" ? null : Number(event.currentTarget.value),
                                })
                              }
                            />
                          </Field>
                        ) : (
                          <div />
                        )}
                      </div>
                      <div className={fieldHintClass}>{conditionText(condition.operator)} 阈值；不可计算不当作未满足。</div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        );
      case "set":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>集合运算</div>
            <Field label="运算">
              <Select
                value={config.operation}
                onChange={(event) =>
                  onConfig({
                    ...config,
                    operation: event.currentTarget.value as "union" | "intersection" | "difference",
                  })
                }
              >
                <option value="union">并集</option>
                <option value="intersection">交集</option>
                <option value="difference">差集</option>
              </Select>
            </Field>
            {config.operation === "difference" ? (
              <Field label="主输入节点" hint="差集保留主输入中不在其他输入里的成员">
                <Select
                  value={config.primary_node_id ?? ""}
                  onChange={(event) =>
                    onConfig({ ...config, primary_node_id: event.currentTarget.value || null })
                  }
                >
                  <option value="">选择主输入</option>
                  {incoming.map((entry) => (
                    <option key={entry.node_id} value={entry.node_id}>
                      {nodeTitle(entry, strategies, units)}
                    </option>
                  ))}
                </Select>
              </Field>
            ) : null}
            <div className={fieldHintClass}>集合分支后汇合仍按原身份去重，不增加数量。</div>
          </div>
        );
      case "sort":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>
              排序依据
              <Button size="sm" icon="plus" onClick={addSortTerm} disabled={formulas.length === 0}>
                添加
              </Button>
            </div>
            <Field label="方法">
              <Select
                value={config.method}
                onChange={(event) =>
                  onConfig({ ...config, method: event.currentTarget.value as "single" | "lexicographic" | "weighted" })
                }
              >
                <option value="single">单项</option>
                <option value="lexicographic">逐项比较</option>
                <option value="weighted">归一化加权</option>
              </Select>
            </Field>
            {formulas.length === 0 ? (
              <Notice tone="warning" title="公式库为空">
                排序项引用公式输出；
                <button type="button" className={cx(linkButtonClass, "inline-flex items-center")} onClick={onOpenFormulas}>
                  先去公式库
                </button>
                添加定义。
              </Notice>
            ) : null}
            {config.terms.length === 0 ? (
              <Notice tone="warning" title="还没有排序项">
                至少添加一个排序项；同分不共用名次。
              </Notice>
            ) : (
              <div className={formStackClass}>
                {config.terms.map((term, index) => (
                  <div className={RULE_ROW} key={index}>
                    <div className={RULE_ROW_HEAD}>
                      <span>排序项 {index + 1}</span>
                      <IconButton
                        icon="trash"
                        label="删除排序项"
                        size={13}
                        onClick={() =>
                          onConfig({
                            ...config,
                            terms: config.terms.filter((_, current) => current !== index),
                          })
                        }
                      />
                    </div>
                    <FormulaUseEditor
                      value={term.use}
                      definitions={formulas}
                      onChange={(use) =>
                        onConfig({
                          ...config,
                          terms: config.terms.map((entry, current) =>
                            current === index ? { ...entry, use } : entry,
                          ),
                        })
                      }
                    />
                    <div className={formGridClass}>
                      <Field label="方向">
                        <Select
                          value={term.direction}
                          onChange={(event) =>
                            onConfig({
                              ...config,
                              terms: config.terms.map((entry, current) =>
                                current === index
                                  ? { ...entry, direction: event.currentTarget.value as "ascending" | "descending" }
                                  : entry,
                              ),
                            })
                          }
                        >
                          <option value="descending">从大到小</option>
                          <option value="ascending">从小到大</option>
                        </Select>
                      </Field>
                      <Field label="权重">
                        <TextInput
                          type="number"
                          min={0}
                          step="0.1"
                          value={term.weight}
                          onChange={(event) =>
                            onConfig({
                              ...config,
                              terms: config.terms.map((entry, current) =>
                                current === index ? { ...entry, weight: Number(event.currentTarget.value) } : entry,
                              ),
                            })
                          }
                        />
                      </Field>
                    </div>
                  </div>
                ))}
              </div>
            )}
            <div className={fieldHintClass}>
              排序名次从 1 连续编号；后续筛选或截取保留原名次，不自动重排。
            </div>
          </div>
        );
      case "take":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>截取</div>
            <Field label="保留前 N 项">
              <TextInput
                type="number"
                min={0}
                step="1"
                value={config.count}
                onChange={(event) => onConfig({ ...config, count: Number(event.currentTarget.value) })}
              />
            </Field>
            <div className={fieldHintClass}>按当前顺序取前 N 项；N 为 0 表示空集，不是错误。</div>
          </div>
        );
      case "buy":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>买入</div>
            <Field label="交易单元">
              <Select
                value={config.unit_id}
                onChange={(event) => onConfig({ ...config, unit_id: event.currentTarget.value })}
              >
                <option value="">选择单元</option>
                {units.map((unit) => (
                  <option key={unit.unit_id} value={unit.unit_id}>
                    {unit.config.name}
                  </option>
                ))}
              </Select>
            </Field>
            <TradeRuleEditor rule={config.rule} onChange={(rule) => onConfig({ ...config, rule })} />
          </div>
        );
      case "sell":
        return (
          <div className={CONFIG_SECTION}>
            <div className={sideTitleClass}>卖出</div>
            <TradeRuleEditor rule={config.rule} onChange={(rule) => onConfig({ ...config, rule })} />
            <div className={fieldHintClass}>卖出沿用持仓原单元归属，不改变单元。</div>
          </div>
        );
    }
  };

  return (
    <aside className={deckInspectorClass} aria-label="节点检查器">
      <div className="flex h-11 flex-none items-center justify-between gap-2 border-b border-line px-3 [&_h2]:min-w-0 [&_h2]:truncate [&_h2]:text-base [&_h2]:font-semibold">
        <div style={{ minWidth: 0 }}>
          <h2 title={title}>{nodeKindLabel(config.kind)} · {title}</h2>
        </div>
        <div className="flex flex-none items-center gap-1">
          <IconButton icon="trash" label="删除节点" tone="danger" onClick={onDelete} />
          <IconButton
            icon="close"
            label="关闭检查器"
            className="hidden max-[1359px]:inline-flex"
            onClick={onClose}
          />
        </div>
      </div>
      <div className="flex-none px-3">
        <Tabs
          label="节点检查器"
          value={tab}
          onChange={setTab}
          items={[
            { id: "params", label: "参数" },
            { id: "result", label: "结果", count: result?.total },
            { id: "snapshot", label: "快照", count: result?.snapshot_ids.length },
          ]}
        />
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-auto p-3">
        <div className={fieldHintClass}>
          节点 <IdText value={node.node_id} length={10} label="节点 ID" />
        </div>
        {problem ? (
          <Notice tone="danger" title="该节点未通过校验">
            <div>{problem.message}</div>
            {problemContext(problem).length > 0 ? (
              <ul className="mt-1 ml-3.5 list-disc p-0 text-micro text-muted">
                {problemContext(problem).map((entry) => (
                  <li key={entry}>{entry}</li>
                ))}
              </ul>
            ) : null}
          </Notice>
        ) : null}

        {tab === "params" ? parameters() : null}

        {tab === "result" ? (
          result ? (
            <div className={CONFIG_SECTION}>
              <div className={sideTitleClass}>本轮结果</div>
              <div className="grid grid-cols-2 gap-2">
                <div className={SUMMARY_CELL}>
                  <span>状态</span>
                  <b style={{ fontSize: 14 }}>{resultText(result.status)}</b>
                </div>
                <div className={SUMMARY_CELL}>
                  <span>成员</span>
                  <b>{result.total}</b>
                </div>
                <div className={SUMMARY_CELL}>
                  <span>未通过</span>
                  <b>{result.rejected_total}</b>
                </div>
                <div className={SUMMARY_CELL}>
                  <span>快照</span>
                  <b>{result.snapshot_ids.length}</b>
                </div>
              </div>
              <div className={fieldHintClass}>截止 {formatDateTime(result.deadline)}</div>
              {result.status === "succeeded" && result.total === 0 ? (
                <Notice tone="neutral" title="成功空集">
                  0 个成员是合法结果，不是读取失败；下游不应消费其他状态。
                </Notice>
              ) : null}
              {result.problem ? (
                <Notice tone="warning" title="节点问题">
                  {result.problem.message}
                </Notice>
              ) : null}
              <div className={sideTitleClass} style={{ marginTop: 6 }}>
                输入证据
              </div>
              {result.inputs.length === 0 ? (
                <div className={fieldHintClass}>该节点没有记录输入证据。</div>
              ) : (
                <div className={formStackClass}>
                  {result.inputs.map((stamp) => (
                    <div className={RULE_ROW} key={stamp.input_id}>
                      <div className={RULE_ROW_HEAD}>
                        <span>{stamp.source}</span>
                        <IdText value={stamp.input_id} length={6} label="输入 ID" />
                      </div>
                      <div className={kvClass}>
                        <div className={kvRowClass}>
                          <dt>接收</dt>
                          <dd>{formatDateTime(stamp.received_at)}</dd>
                        </div>
                        <div className={kvRowClass}>
                          <dt>交易日</dt>
                          <dd>{stamp.trading_date}</dd>
                        </div>
                        <div className={kvRowClass}>
                          <dt>源时点</dt>
                          <dd>{stamp.source_time ? formatDateTime(stamp.source_time) : "未提供"}</dd>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
              <div className={formGridClass}>
                <Button onClick={onOpenMembers} disabled={!result}>
                  查看成员
                </Button>
                <Button onClick={onOpenRejected} disabled={!result || result.rejected_total === 0}>
                  查看未通过
                </Button>
              </div>
            </div>
          ) : (
            <EmptyState
              icon="history"
              title={run ? "该节点在本轮没有结果" : "本轮尚未运行"}
              description={
                run
                  ? "节点可能尚未执行、被上游阻断，或已停用。切到「节点结果」查看完整状态。"
                  : "触发轮次后会固定修订和公式快照；在此之前参数仍可编辑。"
              }
            />
          )
        ) : null}

        {tab === "snapshot" ? (
          result && result.snapshot_ids.length > 0 ? (
            <div className={CONFIG_SECTION}>
              <div className={sideTitleClass}>轮次公式快照</div>
              <div className={fieldHintClass}>快照固定的是轮次启动时的公式内容与参数，不使用当前定义。</div>
              <div className={formStackClass}>
                {result.snapshot_ids.map((snapshotId) => (
                  <div className={RULE_ROW} key={snapshotId}>
                    <div className={RULE_ROW_HEAD}>
                      <IdText value={snapshotId} length={10} label="快照 ID" />
                      <Button size="sm" onClick={() => onOpenSnapshot(snapshotId)}>
                        查看内容
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <EmptyState
              icon="file"
              title="没有公式快照"
              description="该节点本轮未产生快照，或尚未运行。快照不会用当前公式定义重算。"
            />
          )
        ) : null}
      </div>
      <div className="flex flex-none items-center justify-between gap-2 border-t border-line px-3 py-2.5">
        <Button size="sm" className="flex-none" onClick={onRevert} disabled={!dirty} title="整张草稿回到已保存修订">
          放弃全部改动
        </Button>
        <span className={cx(fieldHintClass, "text-right")}>保存修订在画布工具条</span>
      </div>
    </aside>
  );
}
