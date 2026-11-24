import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { ServiceStatus } from "../api/types";
import { ToastProvider } from "../components/ui";
import { StatusPage } from "./StatusPage";

const statuses: ServiceStatus[] = [
  { service: "gushi", state: "limited", checked_at: null, reason: "必要设置未配置" },
  { service: "eltdx", state: "unknown", checked_at: null, reason: "尚无验证证据" },
  { service: "terminal", state: "limited", checked_at: null, reason: "必要设置未配置" },
  {
    service: "calendar",
    state: "closed",
    checked_at: "2026-11-22T09:50:42Z",
    reason: null,
  },
  {
    service: "scheduler",
    state: "available",
    checked_at: "2026-11-22T09:50:42Z",
    reason: null,
  },
  {
    service: "reconciliation",
    state: "available",
    checked_at: "2026-11-22T09:50:38Z",
    reason: null,
  },
];

describe("status page", () => {
  it("逐服务展示状态与脱敏原因", async () => {
    vi.spyOn(api.admin, "status").mockResolvedValue(statuses);
    render(
      <ToastProvider>
        <StatusPage />
      </ToastProvider>,
    );

    expect(await screen.findByText("服务证据")).toBeInTheDocument();
    expect(screen.getAllByText("必要设置未配置")).toHaveLength(2);
    expect(screen.getAllByText("休市")).toHaveLength(2);
    expect(screen.getAllByText("受限")).toHaveLength(3);
    expect(screen.getByText(/逐服务展示最近一次可验证的证据/)).toBeInTheDocument();
  });
});
