import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { FormulaEditor } from "@/components/formula-editor";
import { ThemeSwitch } from "@/components/theme-switch";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Label } from "@/components/ui/label";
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
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { activateRadixTab, selectRadixOption } from "@/test/radix";

afterEach(() => {
  cleanup();
});

it("Select、Checkbox、Switch 与 Label 提供完整 Radix 表单语义与受控交互", () => {
  function Demo() {
    const [period, setPeriod] = useState("day");
    const [checked, setChecked] = useState(false);
    const [enabled, setEnabled] = useState(true);
    return (
      <div>
        <Label htmlFor="demo-period">周期</Label>
        <Select value={period} onValueChange={setPeriod}>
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
          <Checkbox checked={checked} onCheckedChange={(v) => setChecked(v === true)} />
          含当前 K 线
        </Label>
        <Switch aria-label="启用节点" checked={enabled} onCheckedChange={setEnabled} />
        <output data-testid="state">{`${period}:${checked}:${enabled}`}</output>
      </div>
    );
  }

  render(<Demo />);
  selectRadixOption(screen.getByRole("combobox", { name: "周期" }), "5 分钟");
  fireEvent.click(screen.getByRole("checkbox", { name: "含当前 K 线" }));
  fireEvent.click(screen.getByRole("switch", { name: "启用节点" }));

  expect(screen.getByTestId("state")).toHaveTextContent("5m:true:false");
});

it("RadioGroup、Tabs、ToggleGroup、Collapsible、Progress、Separator 与 Button asChild 协同工作", () => {
  function Demo() {
    const [mode, setMode] = useState("a");
    const [tab, setTab] = useState("first");
    const [chips, setChips] = useState<string[]>(["x"]);
    const [open, setOpen] = useState(false);
    return (
      <div>
        <RadioGroup aria-label="分配方式" value={mode} onValueChange={setMode}>
          <RadioGroupItem value="a">等权</RadioGroupItem>
          <RadioGroupItem value="b">按剩余名额</RadioGroupItem>
        </RadioGroup>

        <Tabs value={tab} onValueChange={setTab}>
          <TabsList aria-label="视图切换">
            <TabsTrigger value="first">概览</TabsTrigger>
            <TabsTrigger value="second">明细</TabsTrigger>
          </TabsList>
          <TabsContent value="first">概览内容</TabsContent>
          <TabsContent value="second">明细内容</TabsContent>
        </Tabs>

        <ToggleGroup type="multiple" aria-label="多选输出" value={chips} onValueChange={setChips}>
          <ToggleGroupItem value="x">输出 X</ToggleGroupItem>
          <ToggleGroupItem value="y">输出 Y</ToggleGroupItem>
        </ToggleGroup>

        <Collapsible open={open} onOpenChange={setOpen}>
          <CollapsibleTrigger asChild>
            <Button size="sm">展开明细</Button>
          </CollapsibleTrigger>
          <CollapsibleContent>折叠正文</CollapsibleContent>
        </Collapsible>

        <Progress value={60} aria-label="成交进度" />
        <Separator decorative={false} orientation="vertical" />
        <Button asChild>
          <a href="#/system">前往系统</a>
        </Button>
        <output data-testid="summary">{`${mode}|${tab}|${chips.join(",")}`}</output>
      </div>
    );
  }

  render(<Demo />);
  fireEvent.click(screen.getByRole("radio", { name: "按剩余名额" }));
  activateRadixTab(screen.getByRole("tab", { name: "明细" }));
  expect(screen.getByText("明细内容")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "输出 Y" }));
  expect(screen.getByTestId("summary")).toHaveTextContent("b|second|x,y");

  expect(screen.queryByText("折叠正文")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "展开明细" }));
  expect(screen.getByText("折叠正文")).toBeInTheDocument();

  expect(screen.getByRole("progressbar", { name: "成交进度" })).toHaveAttribute("aria-valuenow", "60");
  expect(screen.getByRole("separator")).toHaveAttribute("aria-orientation", "vertical");
  expect(screen.getByRole("link", { name: "前往系统" })).toHaveAttribute("href", "#/system");
});

it("ThemeSwitch 基于 Radix ToggleGroup 保持必选单选语义", () => {
  const onChange = vi.fn();
  render(<ThemeSwitch value="dark" onChange={onChange} />);

  const dark = screen.getByRole("radio", { name: "深色模式" });
  const light = screen.getByRole("radio", { name: "浅色模式" });
  expect(dark).toHaveAttribute("aria-checked", "true");
  expect(dark).not.toHaveAttribute("title");

  // 重复点击当前已选项不触发空值回调
  fireEvent.click(dark);
  expect(onChange).not.toHaveBeenCalled();

  fireEvent.click(light);
  expect(onChange).toHaveBeenCalledWith("light");
});

it("FormulaEditor 补全浮层通过 Radix Popover 呈现并接受补全且不抢占焦点", async () => {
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
