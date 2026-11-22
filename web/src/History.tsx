import { useState } from "react";
import type { Member } from "./contract.generated";
import { Facts, Jump, List, Resource } from "./shared";
function Members({ items }: { items: Member[] }) {
  if (!items.length) return null;
  return (
    <div className="table-scroll">
      <table>
        <caption>本页成员 · 保留原排序</caption>
        <thead>
          <tr>
            {[
              "市场 / 代码",
              "交易单元",
              "来源身份",
              "快照输出",
              "条件结果",
              "原分数",
              "原名次",
              "排序节点",
              "数量（股）",
            ].map((s) => (
              <th key={s}>{s}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((m) => {
            const pos = "security" in m.subject ? m.subject : null,
              stock = "security" in m.subject ? m.subject.security : m.subject;
            return (
              <tr key={JSON.stringify(m.subject)}>
                <td>
                  {stock.market} <span>{stock.code}</span>
                </td>
                <td>
                  {pos ? <Jump to={{ area: "units", unit_id: pos.unit_id }}>{pos.unit_id}</Jump> : "候选证券"}
                </td>
                <td>{m.source_ids.join("、")}</td>
                <td>
                  <Facts value={m.outputs} />
                </td>
                <td>{m.conditions.map((x) => (x ? "满足" : "不满足")).join("、") || "无"}</td>
                <td>{m.score ?? "—"}</td>
                <td>{m.rank ?? "—"}</td>
                <td>{m.sort_node_id ?? "—"}</td>
                <td>{m.shares ?? "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
import { label } from "./labels";
export function History({
  workflow_id,
  version,
  initialRun = "",
}: {
  workflow_id: string;
  version: number;
  initialRun?: string;
}) {
  const [picked, pick] = useState(initialRun),
    [result, choose] = useState(""),
    [snap, setSnap] = useState("");
  return (
    <section>
      <h2>运行结果</h2>
      <List title="历史轮次（最新在前）" op="list_runs" ids={{ workflow_id }} version={version}>
        {(runs) => {
          const run_id = picked || runs[0]?.run_id;
          return (
            <>
              {runs.map((r) => (
                <button
                  key={r.run_id}
                  aria-pressed={r.run_id === run_id}
                  onClick={() => {
                    pick(r.run_id);
                    choose("");
                    setSnap("");
                  }}
                >
                  {r.run_id} · {label(r.status)}
                </button>
              ))}
              {run_id && (
                <Resource op="get_run" ids={{ run_id }}>
                  {(r) => (
                    <>
                      <Facts value={r} />
                      <details>
                        <summary>轮次所用修订 {r.revision_id}</summary>
                        <SavedRevision workflow_id={workflow_id} revision_id={r.revision_id} />
                      </details>
                      <Jump to={{ area: "execution", run_id }}>查看本轮批次与计划</Jump>
                      <List title="节点结果" op="node_results" ids={{ run_id }}>
                        {(results) => {
                          const active = results.find((x) => x.result_id === result) ?? results[0];
                          return (
                            <>
                              {results.map((n) => (
                                <button
                                  key={n.result_id}
                                  aria-pressed={n === active}
                                  onClick={() => {
                                    choose(n.result_id);
                                    setSnap("");
                                  }}
                                >
                                  {n.node_id} · {label(n.status)}
                                </button>
                              ))}
                              {active && (
                                <>
                                  <Facts value={active} />
                                  {active.status === "succeeded" && active.total === 0 && <p>{active.rejected_total ? "条件不满足" : "成功空集"}</p>}
                                  {!!active.rejected_total && <List title="未通过筛选的成员" op="rejected_members" ids={{ result_id: active.result_id }}>
                                    {(items) => <Members items={items} />}
                                  </List>}
                                  {active.snapshot_ids.map((id) => (
                                    <button key={id} onClick={() => setSnap(id)}>
                                      查看公式快照 {id}
                                    </button>
                                  ))}
                                  {active.snapshot_ids.includes(snap) && (
                                    <Resource op="formula_snapshot" ids={{ snapshot_id: snap }}>
                                      {(s) => <Facts value={s} />}
                                    </Resource>
                                  )}
                                  <List
                                    title="已保存成员"
                                    op="result_members"
                                    ids={{ result_id: active.result_id }}
                                  >
                                    {(items) => <Members items={items} />}
                                  </List>
                                </>
                              )}
                            </>
                          );
                        }}
                      </List>
                    </>
                  )}
                </Resource>
              )}
            </>
          );
        }}
      </List>
    </section>
  );
}
export function SavedRevision({ workflow_id, revision_id }: { workflow_id: string; revision_id: string }) {
  return (
    <Resource op="get_revision" ids={{ workflow_id, revision_id }}>
      {(r) => <Facts value={r} />}
    </Resource>
  );
}
