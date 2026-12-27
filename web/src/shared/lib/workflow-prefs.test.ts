// @vitest-environment node
import { expect, it } from "vitest";

import type { Workflow } from "@/shared/api/resources";
import { rankWorkflows, selectDockWorkflows } from "./workflow-prefs";

function wf(id: string, name: string, opts?: Partial<Workflow>): Workflow {
  return {
    workflow_id: id,
    name,
    revision_id: `rev-${id}`,
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    archived: false,
    entry_count: 1,
    live_authorized_entries: 0,
    simulated_authorized_entries: 0,
    running_entries: opts?.paused || opts?.archived ? 0 : 1,
    run_state: opts?.paused || opts?.archived ? "paused" : "running",
    has_draft: false,
    ...opts,
  };
}

it("按置顶 > 最近访问 > 调度中 > 原顺序排列，且已归档固定在末尾", () => {
  const list = [
    wf("w1", "暂停一", { paused: true }),
    wf("w2", "归档流", { archived: true }),
    wf("w3", "运行一"),
    wf("w4", "最近访问", { paused: true }),
    wf("w5", "置顶流", { paused: true }),
  ];

  const ranked = rankWorkflows(list, ["w5"], ["w4"]);
  expect(ranked.map((w) => w.workflow_id)).toEqual(["w5", "w4", "w3", "w1", "w2"]);
});

it("左下浮空条超过槽位时拆分溢出，并确保当前激活工作流始终可见", () => {
  const list = [
    wf("w1", "流一"),
    wf("w2", "流二"),
    wf("w3", "流三"),
    wf("w4", "流四"),
    wf("w5", "流五"),
  ];

  const normal = selectDockWorkflows(list, "w1", ["w2"], [], 3);
  expect(normal.visible.map((w) => w.workflow_id)).toEqual(["w2", "w1", "w3"]);
  expect(normal.overflow.map((w) => w.workflow_id)).toEqual(["w4", "w5"]);

  const promoted = selectDockWorkflows(list, "w5", ["w2"], [], 3);
  expect(promoted.visible.map((w) => w.workflow_id)).toEqual(["w2", "w1", "w5"]);
  expect(promoted.overflow.map((w) => w.workflow_id)).toEqual(["w3", "w4"]);
});
