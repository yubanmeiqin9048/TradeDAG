import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { request } from "./api";
import { FormulaEditor } from "./Formulas";
import { python } from "./test-contract";

it("正式工作台读取 MA 样例并执行编辑中常数表达式的单证券试算，不开监听端口", async () => {
  // 仅替换传输：将客户端发出的 URL、头和正文交给真实 ASGI 路由；各次请求使用隔离新库。
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const output = python(
      [
        "-c",
        `import json,sys
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi.testclient import TestClient
from app.host import open_workbench
args=json.load(sys.stdin)
base="http://127.0.0.1:9001"
with TemporaryDirectory() as directory, open_workbench(Path(directory)/'db',port=9001) as app, TestClient(app,base_url=base,client=("127.0.0.1",3312),headers={"Origin":base}) as c:
 response=c.request(**args)
 print(json.dumps([response.status_code,response.json()]))`,
      ],
      JSON.stringify({
        url,
        method: init.method,
        headers: Object.fromEntries(new Headers(init.headers)),
        content: init.body,
      }),
    );
    const [status, body] = JSON.parse(output);
    return Response.json(body, { status });
  });
  const initial = await request("get_formula", { formula_id: "ma-cross" });
  render(<FormulaEditor initial={initial} changed={() => {}} />);
  expect(screen.getByLabelText("窗口根数")).toHaveValue(21);
  fireEvent.change(screen.getByLabelText("公式文本"), { target: { value: "快线:123.75; 慢线:0; 金叉:1;" } });
  fireEvent.change(screen.getByLabelText("代码"), { target: { value: "000001" } });
  fireEvent.click(screen.getByText("试算当前草稿"));
  expect(await screen.findByText("123.75")).toBeVisible();
}, 30000);
