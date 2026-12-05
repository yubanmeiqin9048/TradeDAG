import { act, renderHook } from "@testing-library/react";

import { ApiError } from "@/api/client";

import { pollInterval } from "./use-poll";
import { useAction, useCommand } from "./use-command";

describe("命令身份", () => {
  it("失败重试复用同一键，成功后换新键", async () => {
    const keys: string[] = [];
    let fail = true;
    const action = async (key: string) => {
      keys.push(key);
      if (fail) throw new ApiError(503, { code: "commit_unknown", message: "未知" });
      return "ok";
    };
    const { result } = renderHook(() => useCommand(action));
    await act(async () => void (await result.current.run()));
    expect(result.current.error?.problem.code).toBe("commit_unknown");
    fail = false;
    await act(async () => void (await result.current.run()));
    await act(async () => void (await result.current.run()));
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it("明确拒绝后换新键，网络中断沿用原键", async () => {
    const keys: string[] = [];
    let error: ApiError | null = new ApiError(422, { code: "invalid", message: "输入不合法" });
    const action = async (key: string) => {
      keys.push(key);
      if (error) throw error;
      return "ok";
    };
    const { result } = renderHook(() => useCommand(action));
    await act(async () => void (await result.current.run()));
    expect(result.current.uncertain).toBe(false);
    error = new ApiError(0, { code: "commit_unknown", message: "未知" });
    await act(async () => void (await result.current.run()));
    expect(result.current.uncertain).toBe(true);
    error = null;
    await act(async () => void (await result.current.run()));
    expect(keys[1]).not.toBe(keys[0]);
    expect(keys[2]).toBe(keys[1]);
  });
});

describe("非交易写请求", () => {
  it("不生成命令身份，结果未知时标记 uncertain，成功后清除错误", async () => {
    const calls: unknown[][] = [];
    let fail = true;
    const action = async (...args: unknown[]) => {
      calls.push(args);
      if (fail) throw new ApiError(0, { code: "commit_unknown", message: "未知" });
      return "ok";
    };
    const { result } = renderHook(() => useAction(action));
    await act(async () => void (await result.current.run("u1")));
    expect(result.current.uncertain).toBe(true);
    fail = false;
    await act(async () => void (await result.current.run("u1")));
    expect(result.current.error).toBeUndefined();
    expect(calls).toEqual([["u1"], ["u1"]]);
  });
});

describe("刷新间隔", () => {
  it("竞价时段每秒，其余五秒", () => {
    expect(pollInterval(new Date("2026-11-24T01:25:42Z"))).toBe(1000);
    expect(pollInterval(new Date("2026-11-24T02:30:00Z"))).toBe(5000);
    expect(pollInterval(new Date("2026-11-24T06:58:00Z"))).toBe(1000);
  });
});
