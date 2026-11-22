import { render, fireEvent, screen } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { Settings } from "./Settings";
import { page, transport } from "./test-transport";
it("凭据失败不回显；新格式备份仅恢复到明确的隔离目录", async () => {
  const backup = { backup_id: "b1", store_id: "s1", format: "trading.workbench.backup/1" };
  const calls = transport((m, p) =>
    p === "/connections"
      ? [{ connection_id: "gushi", credential_configured: false, endpoint: "test.local" }]
      : p.endsWith("/credential")
        ? Response.json({ code: "invalid", message: "do-not-display" }, { status: 422 })
        : p === "/backups" && m === "GET"
          ? page([backup])
          : p.endsWith("/restore")
            ? { restore_id: "restore-1", backup_id: "b1", store_id: "s1", directory: "C:/isolated" }
            : backup,
  );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<Settings />);
  fireEvent.change(await screen.findByLabelText("新凭据"), { target: { value: "do-not-display" } });
  fireEvent.click(screen.getByText("替换凭据"));
  expect(await screen.findByRole("alert")).not.toHaveTextContent("do-not-display");
  expect(screen.getByLabelText("新凭据")).toHaveValue("");
  fireEvent.click(await screen.findByText("选择备份 b1"));
  fireEvent.click(screen.getByText("校验备份"));
  await screen.findByText("备份校验通过");
  fireEvent.change(screen.getByLabelText("隔离目标空目录"), { target: { value: "C:/isolated" } });
  fireEvent.click(screen.getByText("恢复到隔离目录"));
  expect(await screen.findByText("已恢复隔离副本，运行现场未切换。")).toBeVisible();
  expect(calls.at(-1)).toMatchObject({ path: "/backups/b1/restore", body: { directory: "C:/isolated" } });
});
