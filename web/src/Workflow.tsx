import { useState } from "react";
import { Refusal, request } from "./api";
import type { Graph_Input, Revision, Workflow } from "./contract.generated";
import { Canvas } from "./Canvas";
import { History, SavedRevision } from "./History";
import { Action, Jump, List, Resource, useDraftGuard, useNav } from "./shared";
export function Workflows() {
  const { route, go } = useNav(),
    [name, setName] = useState(""),
    [version, refresh] = useState(0);
  const workflow_id = route.workflow_id;
  return (
    <>
      <h1>工作流</h1>
      <label>
        新工作流名称
        <input value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <Action
        disabled={!name.trim()}
        identity={name}
        run={async (key) => {
          const w = await request("create_workflow", {}, { name }, {}, key);
          refresh((n) => n + 1);
          go({ area: "workflows", workflow_id: w.workflow_id });
        }}
      >
        新建工作流
      </Action>
      <List title="工作流目录" op="list_workflows" version={version}>
        {(rows) =>
          rows.map((w) => (
            <Jump key={w.workflow_id} to={{ area: "workflows", workflow_id: w.workflow_id }}>
              {w.name} · {w.archived ? "已归档" : w.paused ? "暂停" : "启用"}
            </Jump>
          ))
        }
      </List>
      {workflow_id && (
        <Resource op="get_workflow" ids={{ workflow_id }}>
          {(w) => (
            <Resource op="get_revision" ids={{ workflow_id, revision_id: w.revision_id }}>
              {(rev) => (
                <WorkflowEditor
                  key={workflow_id}
                  initial={w}
                  revision={rev}
                  changed={() => refresh((n) => n + 1)}
                />
              )}
            </Resource>
          )}
        </Resource>
      )}
      {workflow_id && route.revision_id && (
        <section>
          <h2>引用位置 · {route.node_id}</h2>
          <SavedRevision workflow_id={workflow_id} revision_id={route.revision_id} />
        </section>
      )}
    </>
  );
}
export function WorkflowEditor({
  initial,
  revision,
  changed,
}: {
  initial: Workflow;
  revision: Revision;
  changed: () => void;
}) {
  const { route, go } = useNav();
  const [w, setW] = useState(initial),
    [base, setBase] = useState(revision),
    [graph, setGraph] = useState<Graph_Input>(revision.graph),
    [selected, select] = useState(route.node_id ?? ""),
    [name, setName] = useState(initial.name),
    [conflict, setConflict] = useState(false),
    [version, refresh] = useState(0),
    [runId, setRunId] = useState(route.run_id ?? "");
  const dirty = JSON.stringify(graph) !== JSON.stringify(base.graph),
    ids = { workflow_id: w.workflow_id };
  useDraftGuard(dirty);
  function saved(r: Revision) {
    setBase(r);
    setGraph((current) => (current === graph ? r.graph : current));
    setW((prev) => ({ ...prev, revision_id: r.revision_id }));
    setConflict(false);
    changed();
  }
  function error(e: unknown) {
    if (e instanceof Refusal) {
      if (e.problem.code === "revision_conflict") setConflict(true);
      if (e.problem.node_id) select(e.problem.node_id);
    }
  }
  async function validate(key: string) {
    await request("validate_graph", ids, graph, {}, key);
  }
  const control = (next: Workflow) => {
    setW(next);
    changed();
  };
  return (
    <>
      <h2>{w.name}</h2>
      <p>
        已保存修订 {base.revision_id} · {dirty ? "未保存草稿" : "与已保存修订一致"} ·{" "}
        {w.archived ? "已归档" : w.paused ? "运行已暂停" : "运行已启用"} · 提交授权{w.authorized ? "开启" : "关闭"}
      </p>
      <details>
        <summary>名称与归档管理</summary>
        <label>
          工作流名称
          <input value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <Action
          disabled={!name.trim()}
          identity={name}
          run={async (k) => control(await request("rename_workflow", ids, { name }, {}, k))}
        >
          重命名
        </Action>
        <Action
          disabled={!name.trim()}
          identity={name}
          run={async (k) => {
            const copy = await request("copy_workflow", ids, { name }, {}, k);
            changed();
            go({ area: "workflows", workflow_id: copy.workflow_id });
          }}
        >
          复制已保存工作流
        </Action>
        <Action
          warn={
            w.archived ? "恢复配置，不自动继承提交许可。" : "归档将暂停并关闭授权，未发计划失效；原单仍须核对。"
          }
          run={async (k) =>
            control(await request(w.archived ? "restore_workflow" : "archive_workflow", ids, undefined, {}, k))
          }
        >
          {w.archived ? "恢复工作流" : "归档工作流"}
        </Action>
      </details>
      <Action
        disabled={w.archived}
        warn={w.paused ? "恢复运行，不重放旧任务。" : "暂停使未发计划失效，原单继续核对，不自动撤单。"}
        run={async (k) =>
          control(await request(w.paused ? "resume_workflow" : "pause_workflow", ids, undefined, {}, k))
        }
      >
        {w.paused ? "恢复运行" : "暂停运行"}
      </Action>
      <Action
        disabled={w.archived}
        identity={String(w.authorized)}
        warn={
          w.authorized
            ? "关闭提交授权，未发计划失效，不自动撤单。"
            : `为 ${w.name} 开启真实提交许可？自动节点可能真实发单。`
        }
        run={async (k) => control(await request("set_authorization", ids, { authorized: !w.authorized }, {}, k))}
      >
        {w.authorized ? "关闭提交授权" : "开启提交授权"}
      </Action>
      <Action
        disabled={w.archived || w.paused}
        identity={base.revision_id}
        warn={`只运行已保存修订 ${base.revision_id}，草稿不参与。${w.authorized ? "提交授权已开启，可能真实发单。" : "提交授权关闭。"}`}
        run={async (k) => {
          const r = await request("trigger_run", ids, { revision_id: base.revision_id }, {}, k);
          setRunId(r.run_id);
          refresh((n) => n + 1);
        }}
      >
        运行已保存修订 {base.revision_id}
      </Action>
      <Canvas graph={graph} change={setGraph} selected={selected} select={select} />
      <Action identity={JSON.stringify(graph)} run={validate} onError={error}>
        校验整图
      </Action>
      <Action
        disabled={!dirty || conflict || w.archived}
        identity={JSON.stringify([base.revision_id, graph])}
        onError={error}
        run={async (k) => {
          await validate(k);
          saved(await request("save_revision", ids, { expected_revision_id: base.revision_id, graph }, {}, k));
        }}
      >
        校验并保存新修订
      </Action>
      <Action
        warn={dirty ? "重新载入会放弃当前草稿，继续？" : undefined}
        run={async () => {
          const fresh = await request("get_workflow", ids);
          const r = await request("get_revision", { ...ids, revision_id: fresh.revision_id });
          setW(fresh);
          saved(r);
          select("");
        }}
      >
        重新载入已保存修订
      </Action>
      <History key={runId} initialRun={runId} workflow_id={w.workflow_id} version={version} />
    </>
  );
}
