// @vitest-environment node
import { describe, expect, it } from "vitest";

import type { StrategyGroup } from "@/shared/api/resources";
import {
  encodeSourceRef,
  formatSourceIdLabel,
  formatSourceRefLabel,
  parseSourceRef,
  resolveSourceRef,
  sourceSelectorGroups,
} from "./source-catalog";

const GROUPS: StrategyGroup[] = [
  {
    plugin_id: "alpha_src",
    plugin_name: "来源甲",
    available: true,
    reason: null,
    strategies: [
      { plugin_id: "alpha_src", strategy_id: "top10", name: "精选十股", point_in_time: true },
      { plugin_id: "alpha_src", strategy_id: "nested/a", name: "分段策略", point_in_time: true },
    ],
  },
  {
    plugin_id: "beta_src",
    plugin_name: "来源乙",
    available: true,
    reason: null,
    strategies: [{ plugin_id: "beta_src", strategy_id: "top10", name: "精选十股", point_in_time: true }],
  },
  {
    plugin_id: "broken_src",
    plugin_name: "故障来源",
    available: false,
    reason: "插件启动失败",
    strategies: [],
  },
];

describe("来源策略目录映射与插件缺失状态", () => {
  it("支持 (plugin_id, strategy_id) 与复合键互转，允许 strategy_id 含斜杠", () => {
    expect(encodeSourceRef("alpha_src", "top10")).toBe("alpha_src/top10");
    expect(encodeSourceRef("alpha_src", "nested/a")).toBe("alpha_src/nested/a");
    expect(encodeSourceRef("", "top10")).toBe("");
    expect(encodeSourceRef("alpha_src", "")).toBe("");

    expect(parseSourceRef("alpha_src/top10")).toEqual({ plugin_id: "alpha_src", strategy_id: "top10" });
    expect(parseSourceRef("alpha_src/nested/a")).toEqual({ plugin_id: "alpha_src", strategy_id: "nested/a" });
    expect(parseSourceRef("")).toBeNull();
    expect(parseSourceRef("no_slash")).toBeNull();
    expect(parseSourceRef("/leading")).toBeNull();
    expect(parseSourceRef("trailing/")).toBeNull();
  });

  it("按插件分组精确区分不同插件中同 ID 且同名的策略", () => {
    const a = resolveSourceRef({ plugin_id: "alpha_src", strategy_id: "top10" }, GROUPS);
    const b = resolveSourceRef({ plugin_id: "beta_src", strategy_id: "top10" }, GROUPS);
    expect(a).toEqual({
      state: "available",
      plugin_id: "alpha_src",
      plugin_name: "来源甲",
      strategy_id: "top10",
      strategy_name: "精选十股",
    });
    expect(b).toEqual({
      state: "available",
      plugin_id: "beta_src",
      plugin_name: "来源乙",
      strategy_id: "top10",
      strategy_name: "精选十股",
    });
    expect(formatSourceRefLabel({ plugin_id: "alpha_src", strategy_id: "top10" }, GROUPS)).toBe("来源甲 · 精选十股");
    expect(formatSourceRefLabel({ plugin_id: "beta_src", strategy_id: "top10" }, GROUPS)).toBe("来源乙 · 精选十股");
  });

  it("复合键和目录匹配保留两个标识的原始空格", () => {
    const ref = { plugin_id: " alpha_src ", strategy_id: " nested/a " };
    const groups: StrategyGroup[] = [{
      plugin_id: ref.plugin_id,
      plugin_name: "保留空格的来源",
      available: true,
      reason: null,
      strategies: [{ ...ref, name: "保留空格的策略", point_in_time: true }],
    }];
    const encoded = encodeSourceRef(ref.plugin_id, ref.strategy_id);
    expect(encoded).toBe(" alpha_src / nested/a ");
    expect(parseSourceRef(encoded)).toEqual(ref);
    expect(resolveSourceRef(ref, groups)).toMatchObject({ state: "available", ...ref });
    expect(sourceSelectorGroups(groups)[0].options[0].value).toBe(encoded);
    expect(encodeSourceRef(" ", ref.strategy_id)).toBe("");
    expect(parseSourceRef(`${ref.plugin_id}/  `)).toBeNull();
    expect(resolveSourceRef({ ...ref, strategy_id: " " }, groups)).toEqual({ state: "unset" });
  });

  it("区分插件缺失、插件不可用、策略未提供与未选策略四种状态", () => {
    expect(resolveSourceRef({ plugin_id: "", strategy_id: "" }, GROUPS)).toEqual({ state: "unset" });
    expect(formatSourceRefLabel({ plugin_id: "", strategy_id: "" }, GROUPS)).toBe("未选策略");

    expect(resolveSourceRef({ plugin_id: "removed_src", strategy_id: "top10" }, GROUPS)).toEqual({
      state: "plugin_missing",
      plugin_id: "removed_src",
      strategy_id: "top10",
    });
    expect(formatSourceRefLabel({ plugin_id: "removed_src", strategy_id: "top10" }, GROUPS)).toBe(
      "removed_src · top10（插件缺失）",
    );

    expect(resolveSourceRef({ plugin_id: "broken_src", strategy_id: "top10" }, GROUPS)).toEqual({
      state: "plugin_unavailable",
      plugin_id: "broken_src",
      plugin_name: "故障来源",
      strategy_id: "top10",
      reason: "插件启动失败",
    });
    expect(formatSourceRefLabel({ plugin_id: "broken_src", strategy_id: "top10" }, GROUPS)).toBe(
      "故障来源 · top10（插件不可用）",
    );

    expect(resolveSourceRef({ plugin_id: "alpha_src", strategy_id: "gone" }, GROUPS)).toEqual({
      state: "strategy_missing",
      plugin_id: "alpha_src",
      plugin_name: "来源甲",
      strategy_id: "gone",
    });
    expect(formatSourceRefLabel({ plugin_id: "alpha_src", strategy_id: "gone" }, GROUPS)).toBe(
      "来源甲 · gone（策略未提供）",
    );
  });

  it("选择器分组仅展示可用插件策略，并可格式化成员 source_ids", () => {
    expect(sourceSelectorGroups(GROUPS)).toEqual([
      {
        plugin_id: "alpha_src",
        plugin_name: "来源甲",
        options: [
          { value: "alpha_src/top10", label: "精选十股", strategy_id: "top10" },
          { value: "alpha_src/nested/a", label: "分段策略", strategy_id: "nested/a" },
        ],
      },
      {
        plugin_id: "beta_src",
        plugin_name: "来源乙",
        options: [{ value: "beta_src/top10", label: "精选十股", strategy_id: "top10" }],
      },
    ]);
    expect(formatSourceIdLabel("alpha_src/top10", GROUPS)).toBe("来源甲 · 精选十股");
    expect(formatSourceIdLabel("beta_src/top10", GROUPS)).toBe("来源乙 · 精选十股");
    expect(formatSourceIdLabel("removed_src/top10", GROUPS)).toBe("removed_src · top10（插件缺失）");
    expect(formatSourceIdLabel("broken_src/top10", GROUPS)).toBe("故障来源 · top10（插件不可用）");
  });
});
