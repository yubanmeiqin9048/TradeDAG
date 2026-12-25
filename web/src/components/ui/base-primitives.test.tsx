import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { renderWithRouter } from "@/test/router";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { EnvironmentDot, EnvironmentPill } from "@/components/environment-pill";
import { FormulaEditor } from "@/components/formula-editor";
import { ThemeSwitch } from "@/components/theme-switch";
import { Badge } from "@/components/ui/badge";
import { Button, ButtonLink } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Label } from "@/components/ui/label";
import { NumberInput } from "@/components/ui/number-input";
import { Progress } from "@/components/ui/progress";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { StatusDot } from "@/components/ui/status-dot";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { selectOption } from "@/test/ui";

afterEach(() => {
  cleanup();
});

it("Select、Checkbox、Switch、NumberInput 与 Label 提供完整 Base UI 表单语义与受控交互", async () => {
  function Demo() {
    const [period, setPeriod] = useState<string | null>("day");
    const [checked, setChecked] = useState(false);
    const [enabled, setEnabled] = useState(true);
    const [count, setCount] = useState(10);
    return (
      <div>
        <Label htmlFor="demo-period">周期</Label>
        <Select
          value={period}
          items={{ day: "日线", "5m": "5 分钟" }}
          onValueChange={setPeriod}
        >
          <SelectTrigger id="demo-period" aria-label="周期">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              <SelectItem value="day">日线</SelectItem>
              <SelectItem value="5m">5 分钟</SelectItem>
            </SelectGroup>
          </SelectContent>
        </Select>
        <Label>
          <Checkbox checked={checked} onCheckedChange={setChecked} />
          含当前 K 线
        </Label>
        <Switch aria-label="启用节点" checked={enabled} onCheckedChange={setEnabled} />
        <NumberInput aria-label="数量" integer value={count} onChange={setCount} />
        <output data-testid="state">{`${period}:${checked}:${enabled}:${count}`}</output>
      </div>
    );
  }

  render(<Demo />);
  expect(screen.getByRole("combobox", { name: "周期" })).toHaveTextContent("日线");
  await selectOption(screen.getByRole("combobox", { name: "周期" }), "5 分钟");
  fireEvent.click(screen.getByRole("checkbox", { name: "含当前 K 线" }));
  fireEvent.click(screen.getByRole("switch", { name: "启用节点" }));
  fireEvent.change(screen.getByRole("textbox", { name: "数量" }), { target: { value: "25" } });

  expect(screen.getByTestId("state")).toHaveTextContent("5m:true:false:25");
});

it("RadioGroup、Tabs、ToggleGroup、Collapsible、Progress、Separator 与 Button render 协同工作", () => {
  function Demo() {
    const [mode, setMode] = useState("a");
    const [tab, setTab] = useState("first");
    const [chips, setChips] = useState<string[]>(["x"]);
    const [open, setOpen] = useState(false);
    return (
      <div>
        <RadioGroup aria-label="分配方式" value={mode} onValueChange={(v) => setMode(String(v))}>
          <RadioGroupItem value="a">等权</RadioGroupItem>
          <RadioGroupItem value="b">按剩余名额</RadioGroupItem>
        </RadioGroup>

        <Tabs value={tab} onValueChange={(v) => setTab(String(v))}>
          <TabsList aria-label="视图切换">
            <TabsTrigger value="first">概览</TabsTrigger>
            <TabsTrigger value="second">明细</TabsTrigger>
          </TabsList>
          <TabsContent value="first">概览内容</TabsContent>
          <TabsContent value="second">明细内容</TabsContent>
        </Tabs>

        <ToggleGroup multiple aria-label="多选输出" value={chips} onValueChange={setChips}>
          <ToggleGroupItem value="x">输出 X</ToggleGroupItem>
          <ToggleGroupItem value="y">输出 Y</ToggleGroupItem>
        </ToggleGroup>

        <Collapsible open={open} onOpenChange={setOpen} className="overflow-hidden" data-testid="demo-collapsible">
          <CollapsibleTrigger render={<Button size="sm" />}>
            展开明细
          </CollapsibleTrigger>
          <CollapsibleContent>折叠正文</CollapsibleContent>
        </Collapsible>

        <Progress value={60} aria-label="成交进度" />
        <Separator orientation="vertical" />
        <ButtonLink to="/plugins">前往系统</ButtonLink>
        <output data-testid="summary">{`${mode}|${tab}|${chips.join(",")}`}</output>
      </div>
    );
  }

  renderWithRouter(<Demo />);
  fireEvent.click(screen.getByRole("radio", { name: "按剩余名额" }));
  fireEvent.click(screen.getByRole("tab", { name: "明细" }));
  expect(screen.getByText("明细内容")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "输出 Y" }));
  expect(screen.getByTestId("summary")).toHaveTextContent("b|second|x,y");

  expect(screen.getByTestId("demo-collapsible")).toHaveClass("shrink-0", "overflow-hidden");
  expect(screen.queryByText("折叠正文")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "展开明细" }));
  expect(screen.getByText("折叠正文")).toBeInTheDocument();

  const progress = screen.getByRole("progressbar", { name: "成交进度" });
  expect(progress).toHaveAttribute("aria-valuenow", "60");
  expect(progress).toHaveClass("shrink-0");
  expect(screen.getByRole("separator")).toHaveAttribute("aria-orientation", "vertical");
  expect(screen.getByRole("link", { name: "前往系统" })).toHaveAttribute("href", "/#/plugins");
});

it("Button 的 render 保留原生按钮类型、表单行为和状态样式", () => {
  const submit = vi.fn((event) => event.preventDefault());
  const view = (disabled: boolean) => (
    <form onSubmit={submit}>
      <Button render={<button />} disabled={disabled} className={(state) => state.disabled ? "opacity-50" : "h-7"}>
        检查
      </Button>
    </form>
  );
  const { rerender } = render(view(false));
  const button = screen.getByRole("button", { name: "检查" });
  expect(button).toHaveAttribute("type", "button");
  expect(button).toHaveClass("h-7");
  expect(button).not.toHaveClass("h-8");
  fireEvent.click(button);
  expect(submit).not.toHaveBeenCalled();
  rerender(view(true));
  expect(button).toBeDisabled();
  expect(button).toHaveClass("opacity-50");
});

it("ThemeSwitch 基于 Base UI RadioGroup 保持必选单选语义", () => {
  const onChange = vi.fn();
  render(<ThemeSwitch value="dark" onChange={onChange} />);

  const dark = screen.getByRole("radio", { name: "深色模式" });
  const light = screen.getByRole("radio", { name: "浅色模式" });
  expect(dark).toHaveAttribute("aria-checked", "true");
  expect(dark).not.toHaveAttribute("title");

  fireEvent.click(dark);
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(light);
  expect(onChange).toHaveBeenCalledWith("light");
});

it("FormulaEditor 补全浮层通过 Base UI Popover 呈现并接受补全且不抢占焦点", async () => {
  function EditorHost() {
    const [text, setText] = useState("值:");
    return <FormulaEditor value={text} onChange={setText} />;
  }

  render(<EditorHost />);
  const input = screen.getByRole("textbox", { name: "公式文本" }) as HTMLTextAreaElement;
  fireEvent.focus(input);
  input.setSelectionRange(2, 2);
  fireEvent.keyDown(input, { key: " ", ctrlKey: true });

  const listbox = await screen.findByRole("listbox", { name: "补全候选" });
  expect(listbox).toBeInTheDocument();

  fireEvent.keyDown(input, { key: "Escape" });
  expect(screen.queryByRole("listbox", { name: "补全候选" })).not.toBeInTheDocument();
});

it("StatusDot 与 Badge 遵循暗座舱注意力分层：ok 静默无勾、live 用靛蓝圆点、warn/fail 用淡底语义胶囊", () => {
  const { container } = render(
    <div>
      <span data-testid="dot-ok"><StatusDot tone="ok" /></span>
      <span data-testid="dot-live"><StatusDot tone="live" /></span>
      <span data-testid="dot-mute"><StatusDot tone="mute" /></span>
      <Badge tone="ok" dot>已核对</Badge>
      <Badge tone="ok">全部就绪</Badge>
      <Badge tone="live" dot>跟踪中</Badge>
      <Badge tone="warn" dot>结果未知</Badge>
      <Badge tone="fail" dot>失败</Badge>
      <Badge tone="draft" dot>草稿未发布</Badge>
    </div>,
  );

  expect(screen.getByTestId("dot-ok").querySelector("i.bg-hint")).toBeInTheDocument();
  expect(screen.getByTestId("dot-ok").querySelector("svg")).toBeNull();
  expect(screen.getByTestId("dot-live").querySelector("i.bg-info")).toBeInTheDocument();
  expect(screen.getByTestId("dot-mute").querySelector("i.border-faint")).toBeInTheDocument();

  const reconciled = screen.getByText("已核对");
  expect(reconciled.querySelector("svg")).toBeNull();
  expect(reconciled.querySelector("i")).toBeNull();
  expect(reconciled).toHaveClass("bg-inset", "text-body");

  const ready = screen.getByText("全部就绪");
  expect(ready.querySelector("svg")).toBeNull();
  expect(ready.querySelector("i")).toBeNull();

  const tracking = screen.getByText("跟踪中");
  expect(tracking.querySelector("i.bg-info")).toBeInTheDocument();

  const unknown = screen.getByText("结果未知");
  expect(unknown.querySelector("i")).toBeNull();
  expect(unknown).toHaveClass("bg-warn-surface", "text-warn-fg", "border-warn-border");

  const failed = screen.getByText("失败");
  expect(failed.querySelector("i")).toBeNull();
  expect(failed).toHaveClass("bg-fail-surface", "text-fail-fg", "border-fail-border");

  const draft = screen.getByText("草稿未发布");
  expect(draft.querySelector("i")).toBeNull();
  expect(draft.querySelector("svg")).toBeNull();
  expect(draft).toHaveClass("border-dashed", "border-border", "bg-inset/75", "text-muted-foreground");
  expect(draft).not.toHaveClass("bg-warn-surface", "text-warn-fg");

  expect(container.querySelector(".bg-ok")).toBeNull();
});

it("EnvironmentDot 与 EnvironmentPill 以实心靛蓝圆点和空心紫梅圆环区分实盘与模拟，彻底脱离 warn 琥珀色", () => {
  const { container } = render(
    <div>
      <span data-testid="env-live"><EnvironmentDot environment="live" /></span>
      <span data-testid="env-sim"><EnvironmentDot environment="simulated" size="md" /></span>
      <span data-testid="env-live-off"><EnvironmentDot environment="live" authorized={false} /></span>
      <span data-testid="env-sim-off"><EnvironmentDot environment="simulated" authorized={false} /></span>
      <EnvironmentPill environment="live" />
      <EnvironmentPill environment="simulated" />
      <EnvironmentPill environment="simulated" full />
    </div>,
  );

  const liveDot = screen.getByTestId("env-live").querySelector("i")!;
  expect(liveDot).toHaveAttribute("data-env-dot", "live");
  expect(liveDot).toHaveClass("bg-info", "size-1.5", "rounded-full");

  const simDot = screen.getByTestId("env-sim").querySelector("i")!;
  expect(simDot).toHaveAttribute("data-env-dot", "simulated");
  expect(simDot).toHaveClass("border-[1.75px]", "border-sim", "bg-transparent", "size-2", "rounded-full");
  expect(simDot).not.toHaveClass("bg-warn");

  const liveOff = screen.getByTestId("env-live-off").querySelector("i")!;
  expect(liveOff).toHaveAttribute("data-env-dot", "off");
  expect(liveOff).toHaveClass("border-[1.5px]", "border-faint", "bg-transparent");

  const simOff = screen.getByTestId("env-sim-off").querySelector("i")!;
  expect(simOff).toHaveAttribute("data-env-dot", "off");
  expect(simOff).toHaveClass("border-[1.5px]", "border-faint", "bg-transparent");

  const livePill = screen.getByText("实盘");
  expect(livePill.querySelector('[data-env-dot="live"]')).toBeInTheDocument();

  const simPill = screen.getByText("模拟");
  expect(simPill.querySelector('[data-env-dot="simulated"]')).toBeInTheDocument();

  const simFullPill = screen.getByText("模拟交易");
  expect(simFullPill.querySelector('[data-env-dot="simulated"]')).toBeInTheDocument();

  expect(container.querySelector(".bg-warn")).toBeNull();
});
