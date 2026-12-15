---
name: TradeDAG
description: 供个人管理单个 A 股账户的桌面交易工作台
colors:
  primary: "#222226"
  primary-hover: "#34343a"
  primary-edge: "#17171a"
  primary-foreground: "#ffffff"
  info: "#5e6ad2"
  info-fg: "#4b56c0"
  info-foreground: "#ffffff"
  ring: "#5e6ad2"
  buy: "#d63638"
  buy-fg: "#b42329"
  sell: "#18864b"
  sell-fg: "#146c3d"
  ok: "#18864b"
  ok-fg: "#146c3d"
  warn: "#c86d0c"
  warn-fg: "#9a4d09"
  destructive: "#d13438"
  destructive-foreground: "#ffffff"
  fail-fg: "#b02227"
  background: "#f9f9fa"
  sidebar: "#efeff0"
  sidebar-inset: "#e1e1e2"
  sidebar-foreground: "#595960"
  card: "#ffffff"
  popover: "#ffffff"
  inset: "#f3f3f5"
  secondary: "#eeeeef"
  muted: "#eeeeef"
  accent: "#e2e2e4"
  foreground: "#222226"
  body: "#3c3c42"
  hint: "#55555c"
  muted-foreground: "#606068"
  faint: "#6a6a72"
  border: "#d8d8dd"
  border-soft: "#e4e4e7"
  input: "#ccccd3"
  overlay: "#222226"
  scrollbar: "#c8c8ce"
  dark-background: "#191a23"
  dark-sidebar: "#13131c"
  dark-sidebar-inset: "#1d1e28"
  dark-card: "#21222c"
  dark-popover: "#262733"
  dark-inset: "#161720"
  dark-primary: "#ededf2"
  dark-primary-foreground: "#13131c"
  dark-foreground: "#f1f1f4"
  dark-muted: "#242530"
  dark-accent: "#2c2d38"
  dark-border: "#393c4f"
  dark-input: "#45485e"
  dark-info: "#6e79e8"
  dark-ring: "#7b83eb"
  dark-buy: "#e5484d"
  dark-sell: "#30a46c"
  dark-warn: "#e59326"
  dark-destructive: "#cf353a"
typography:
  headline:
    fontFamily: "Geist, PingFang SC, Microsoft YaHei UI, Noto Sans SC, system-ui, sans-serif"
    fontSize: "17px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.02em"
  title:
    fontFamily: "Geist, PingFang SC, Microsoft YaHei UI, Noto Sans SC, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 600
    lineHeight: 1.375
    letterSpacing: "-0.01em"
  body:
    fontFamily: "Geist, PingFang SC, Microsoft YaHei UI, Noto Sans SC, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "tnum"
  label:
    fontFamily: "Geist, PingFang SC, Microsoft YaHei UI, Noto Sans SC, system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 500
    lineHeight: 1.45
  mono:
    fontFamily: "JetBrains Mono, Cascadia Mono, Consolas, ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.4
    fontFeature: "tnum"
rounded:
  sm: "6px"
  md: "8px"
  lg: "10px"
  xl: "14px"
  full: "9999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
    textColor: "{colors.primary-foreground}"
  button-secondary:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.muted-foreground}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  button-danger:
    backgroundColor: "{colors.destructive}"
    textColor: "{colors.destructive-foreground}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  input-field:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "32px"
  badge-ok:
    backgroundColor: "{colors.inset}"
    textColor: "{colors.body}"
    rounded: "{rounded.md}"
    padding: "0 6px"
    height: "20px"
  switch-checked:
    backgroundColor: "{colors.info}"
    textColor: "{colors.info-foreground}"
    rounded: "{rounded.full}"
    height: "20px"
    width: "36px"
  card-surface:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.xl}"
    padding: "16px"
  nav-item-active:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
    padding: "0 10px"
    height: "36px"
---

# Design System: TradeDAG

## Overview

**Creative North Star: "Swiss Clearing Sheet"**

TradeDAG 采用无色系骨架、微浮内嵌画布与单一克制交互强调色的现代桌面执行台体系（Operate 模式）。浅色模式对标 Linear Light：清润铂灰外框（`#efeff0`）托起低眩光柔雪主画布（`#f9f9fa`）与微浮纯白卡片（`#ffffff`）；深色模式对标 Linear Magic Blue：深靛外轨（`#13131c`）托起沉稳暮蓝主画布（`#191a23`）与微抬升靛灰卡片（`#21222c`），兼顾全天盯盘舒适度与工艺深度。

主操作与导航框架采用高对比墨黑/柔白反色，开关、复选框与焦点环使用单一克制的 Linear 靛蓝强调色，彻底退让大面积装饰性品牌铺色，使 A 股红买、绿卖与琥珀未知警示成为界面上最具穿透力的语义信号。工作台按个人操盘任务收敛为 3 个核心工作区（盘中执行、策略编排、账户账本）与侧栏底部固定「设置」，明确拒绝老式蓝灰后台、卡片套卡片的重边框堆叠，以及一侧竖条装饰。

**Key Characteristics:**
- **微浮圆角内嵌画布**：浅灰/深靛侧栏外轨与带微阴影的圆角主画布（`14px`）自然拉出空间层次，主工作区内部优先采用发丝分隔的无框双栏，避免多层盒子嵌套。
- **无色系骨架与单一克制靛蓝交互态**：主按钮、导航激活态与分段切换使用中性黑白灰阶；开关、复选框、键盘聚焦环与可操作关键数值统一采用克制靛蓝；红、绿、琥珀严格留给 A 股方向、高危确认与未知/受限状态。
- **离线自托管锐利字形**：将可变 WOFF2 字体（Geist + JetBrains Mono）直接打包进本地静态产物，解决 Windows 下西文与数字回退发虚问题，同时坚守零外网请求。
- **任务导向 3+1 信息架构**：顶栏内嵌当前工作区子切页，省去多余次级工具条，把垂直视野还给待处理队列、工作流画布与账本明细。

## Colors

全站调色板全部由 `web/src/index.css` 中的语义 CSS 变量驱动，成对维护浅色（Linear Light）与深色（Linear Magic Blue）两套高对比护眼色阶。

### Primary
- **墨黑主控 / 夜间柔白主控** (`--primary` / `--primary-hover` / `--primary-edge` / `--primary-foreground`): 用于主确认按钮与品牌徽标，零装饰性大面积品牌铺色。
- **克制靛蓝强调色** (`--info` / `--info-fg` / `--info-foreground` / `--ring`): 作为全站唯一克制的交互强调色，专用于激活态开关（`Switch`）、复选框（`Checkbox`）、下拉选中勾号、键盘聚焦环、文本选区、实时运行中（`live`）徽标、关键可操作数值（如未分配余额）与页面内动作跳转链接，不侵入导航底色或静态装饰图标。

### Secondary
- **A 股买红** (`--buy` / `--buy-fg`): 专用于买入方向标识与买入执行节点视觉标记。
- **A 股卖绿** (`--sell` / `--sell-fg`): 专用于卖出方向标识与卖出执行节点视觉标记。

### Tertiary
- **正常绿** (`--ok` / `--ok-fg`): 主要以细腻状态圆点（`StatusDot`）表达服务可用、实时连接正常与已核对状态；健康/完成态徽标采用中性静谧底色（`--inset`）搭配绿色圆点，杜绝满屏绿色胶囊干扰视线。
- **警示琥珀** (`--warn` / `--warn-fg`): 用于 `commit_unknown` 结果未知、服务受限、待补证据与常规倒计时提醒。
- **危险红** (`--destructive` / `--destructive-foreground` / `--fail-fg`): 用于撤单、取消计划、归档等二次确认高危按钮、待确认红点计数与紧迫倒计时（≤15s）。
- **公式语法色** (`--syntax-*`): 仅用于公式文本编辑器的词法高亮，不参与页面常规 UI 装饰。

### Neutral
- **外框侧栏底色** (`--sidebar` / `--sidebar-inset` / `--sidebar-foreground`): 浅色为清润铂灰，深色为深靛外轨，稳重托起主工作画布与底部主题三段切换器。
- **主工作画布与卡片** (`--background` / `--card` / `--popover`): 浅色主画布采用柔雪灰白托起纯白卡片，深色主画布采用暮蓝靛灰逐级抬升至卡片与浮层，避免大片纯白炫光或死黑压抑。
- **柔和井位与分段轨道** (`--inset` / `--muted` / `--secondary` / `--accent`): 用于概览指标井位、右侧票据背景区、分段切换轨道、表头与侧栏导航激活胶囊，与主画布形成克制清晰的平面层级。
- **文字阶梯** (`--foreground` / `--body` / `--hint` / `--muted-foreground` / `--faint`): 浅色采用柔墨灰黑、深色采用月白靛灰，全阶梯在浅/深底面及井位上均满足 WCAG AA 对比度（`--faint` ≥ 4.6:1）。
- **发丝边框阶梯** (`--border` / `--border-soft` / `--input` / `--slot`): 浅色采用细腻冷灰线、深色采用沉稳靛灰线，层次清晰不喧宾夺主。

### Named Rules
**The Achromatic Chrome Rule.** 导航、主按钮、分段切换与普通选中态一律使用中性黑白灰阶，交互激活态（开关、复选框、聚焦环）与关键可操作数值采用单一克制靛蓝强调色；健康/完成状态以中性底色 + 细腻圆点克制呈现，把高饱和色彩严格留给 A 股买卖方向与真正的警示/失败状态。

**The Semantic Token Only Rule.** 组件层只引用语义令牌，不得硬编码十六进制色值或 `white/`、`black/` 透明叠加。

**The Honest Unknown Rule.** 「未知」（`commit_unknown`、缺值、未读）不伪装成 `0` 或成功，必须使用 `warn` / `mute` 语义并持久内联可见。

## Typography

**Display / Headline & Body Font:** Geist（本地可变 WOFF2，中文回退 PingFang SC / Microsoft YaHei UI / Noto Sans SC）
**Mono Font:** JetBrains Mono（本地可变 WOFF2，回退 Cascadia Mono / Consolas）

**Character:** 干净、锐利、零外网依赖的现代桌面排版体系；全局启用 `font-variant-numeric: tabular-nums`，确保秒级刷新倒计时、价格、股数、金额与北京时间严格纵向对齐。

### Hierarchy
- **Headline** (`600`, `17px`, line-height `1.3`, tracking `-0.02em`): 顶栏工作区主标题（盘中执行 / 策略编排 / 账户账本 / 设置）。
- **Detail Headline** (`600`, `19px`, tracking `-0.02em`): 右侧票据详情的标的证券代码与顶部关键计数指标。
- **Modal / Sheet Title** (`600`, `15px`, leading-snug): 对话框与抽屉主标题、公式编辑名称输入。
- **Title** (`600`, `13px`, line-height `1.375`, tracking `-0.01em`): 面板与卡片标题、侧栏品牌名。
- **Body** (`400`, `13px`, line-height `1.5`): 默认正文、说明与队列主行。
- **Label** (`500`, `11px` / `--text-2xs`, line-height `1.45`): 徽标、辅助时间、表头与表单提示。
- **Mono** (`500 至 600`, `12px–14px`, `tabular-nums`): 证券代码、计划/原单/轮次编号、十进制金额、倒计时（`14px`）与公式代码。

### Named Rules
**The Tabular Lock Rule.** 所有价格、金额、股数、百分比、编号与倒计时均采用等宽数字，秒级更新零横向抖动。

**The Readable Read-Only Rule.** 只读字段以清晰纯文本或键值行呈现，不得塞入低对比度的禁用输入框。

## Layout

系统面向 Windows 宽屏桌面（1920px+）及半屏并排券商终端场景（`≤1080px` 自动收折侧栏，`≤1024px` 详情转侧滑抽屉，`<640px` 导航转左侧抽屉）：

- **全局应用壳（`Shell`）**：左侧 `220px` 外轨（可手动或窄屏折叠为 `56px` 纯图标轨）承载 3 个核心工作区（盘中执行 / 策略编排 / 账户账本）与底部固定「设置」+ 主题三段切换；右侧留 `8px` 上下右外缘托起 `14px` 圆角微浮主画布（`≤1080px` 贴边铺满不浪费宽度）。
- **单层顶栏（`52px`）**：左侧展示工作区标题、内嵌分段子视图切换与交易时段徽标；右侧展示全站唯一的运行诊断胶囊（`SystemPulse`）、日期与等宽北京时间。各工作区子切页固定为：
  - **策略编排**：`工作流 | 公式库`
  - **账户账本**：`交易单元 | 原单与核对 | 未分配资产 | 交易费率`
  - **设置**：`插件与终端 | 数据备份`
- **盘中执行（默认首屏）**：主画布内无外层套卡，左栏上方为 4 格紧凑实时概览条（窄屏自动折为 2×2）与单行分段筛选条，下方为无框高密度队列；右栏为柔和井位托起的 `424px` 票据式执行详情卡（`≤1024px` 自动转为 `min(420px, 92vw)` 侧滑抽屉）。
- **策略编排（工作流 + 公式库）**：工作流运行态与编辑态共用单层 `48px` 工作室顶栏——运行态为全出血画布 + 右侧 `300px`/`320px` 停靠栏（触发入口与轮次记录）+ 底部管线结果条；编辑态为无遮挡三栏停靠图编辑器（`204px` 节点面板 | 全出血画布 | `384px` 属性检查器）。公式库采用 `316px` 左列表 + 右柔和井位编辑区无框双栏（宽屏底部试算与引用按 `1.35fr / 1fr` 并排）。
- **账户账本与设置**：账户账本顶部保留 `1.15fr / 1.35fr` 双口径账户概览条，下方按顶栏切页切换交易单元、原单与核对、未分配资产与交易费率；设置页的「插件与终端」宽屏（`≥1280px`）采用 `11fr / 13fr` 左右双栏（左栏「能力选用与终端接入」，右栏「插件与共享配置」，最大内容宽 `1520px`），窄屏自动回落单栏。

## Elevation & Depth

采用 **「外轨托底 + 微浮圆角主画布 + 细腻控件微阴影」** 的分层策略：

- **微阴影建立触感与主次**：主内嵌画布、右侧票据卡与通用卡片使用极克制的 `--surface-shadow`（深色模式附加 `1px` 极淡内描边提亮轮廓）；按钮、输入框、下拉触发器与分段激活态使用 `--control-shadow`，告别死板重边框。
- **浮层深度分层**：弹出菜单、气泡、对话框、侧滑抽屉与轻提示条统一使用 `--popover-shadow`，模态与抽屉遮罩搭配 `--scrim` 与 `2px` 微模糊。

### Shadow Vocabulary
- **Surface Shadow** (`--surface-shadow`): 用于主内嵌画布、票据详情卡与独立业务卡片。
- **Control Shadow** (`--control-shadow`): 用于主/次按钮、输入框、下拉触发器、开关滑块与分段激活态。
- **Popover / Modal Shadow** (`--popover-shadow`): 用于 `Popover`、`DropdownMenu`、`Select`、`Dialog`、`AlertDialog`、`Sheet` 与 `Toast`。
- **Node Shadow** (`--node-shadow` / `--node-shadow-hover`): 用于工作流画布节点卡的静息与悬停轻抬升。
- **Panel Up / Danger Panel Shadow** (`--panel-up-shadow` / `--danger-panel-shadow`): 用于底部吸底操作栏与高危确认底栏的向上柔和阴影。

### Named Rules
**The Quiet Elevation Rule.** 不在静态圆角卡片或节点一侧贴彩色竖条或顶条（不使用单侧色条装饰），层次统一由面差、发丝边框与细腻微阴影表达。

## Shapes

圆角以 `--radius: 0.625rem`（`10px`）为基准派生四级同心体系，并辅以极少数特定几何形态：

- **复选框微角 (`4px`)**：仅用于 `Checkbox` 方形勾选框，明确区别于按钮与药丸开关。
- **极小圆角 (`6px` / `rounded-sm`)**：画布节点角标与紧凑辅助容器。
- **控件圆角 (`8px` / `rounded-md`)**：按钮、输入框、下拉选择器、状态徽标（`Badge`）、内联警示条（`Banner`）与分段激活项。
- **轨道与浮层圆角 (`10px` / `rounded-lg`)**：侧栏导航项、分段切换轨道（`TabsList` / `ToggleGroup` / `ThemeSwitch`）、`Popover` 与 `Select` 下拉弹层、详情内嵌指标井。
- **容器与模态圆角 (`14px` / `rounded-xl`)**：主内嵌画布、业务卡片（`Card`）、票据详情卡、工作流画布节点卡、`Dialog` / `AlertDialog` 与空状态图标容器。
- **全圆角 (`9999px` / `rounded-full`)**：仅用于状态圆点（`StatusDot`）、计数微丸、运行状态胶囊（`SystemPulse`）、画布连线端口与 `Switch` 开关。

## Components

全部交互控件基于 Base UI 原语统一封装，常规交互过渡控制在 `150ms` 内（抽屉滑出 `200ms`，表单抖动 `240ms`），并严格遵循 `prefers-reduced-motion: reduce`。

### Buttons
克制触感、带按压微缩放（`active:scale-[0.98]`）与细腻微阴影，基于 Base UI `Button` 支持 `render` 多态组合，内置 `pending` 加载态（自动禁用、标注 `aria-busy` 与旋转指示器）。四档高度：`lg`（`36px`）、`md`（`32px`，默认）、`sm`（`28px`）、`icon`（`28×28px`）。
- **Primary:** 墨黑实底（深色为柔白）+ 反色文字 + `--control-shadow`，悬停切 `--primary-hover`。
- **Secondary:** 纯白卡面（深色为靛灰卡面）+ 发丝边框 + `--control-shadow`，悬停切 `--accent`。
- **Ghost:** 透明无边框，悬停浮现 `--accent` 柔和底与高对比文字，不常驻边框。
- **Danger:** 危险红实底 + 纯白文字（`--destructive-foreground`），仅用于高危确认动作。

### Badges & Status Dots
静谧、低噪点的状态表达，杜绝满屏高饱和色块。
- **Badge (`h-5`, `8px` 圆角):** 五类语义（`live` 靛蓝微底、`warn` 琥珀微底、`fail` 危险红微底、`ok` 中性井位底配高对比正文、`mute` 柔和灰底），可选 `5px` 语义圆点。
- **StatusDot (`6px` / `8px` 全圆角):** 五类语义圆点，支持柔和外环（`ring`）与呼吸态（`pulse`），作为健康/在线状态的主要彩色锚点。

### Switches & Checkboxes
采用全站统一的克制靛蓝交互激活态（`--info` + `--info-foreground`）。
- **Switch:** 全圆角药丸轨道（`sm` `28×16px` / `md` `36×20px`），未选为 `--input`，选中切换 `--info` 靛蓝并滑动纯白微阴影圆块。
- **Checkbox:** `16×16px` 方形（`4px` 圆角），静息为 `--card` + `--input` 边框，选中填充 `--info` 与纯白勾选符号。

### Inputs & Selects
- 卡片表面（浅色纯白、深色暮蓝靛灰 `--card`）+ 细腻 `--input` 边框 + `--control-shadow`；标准高度 `32px`（紧凑 `Select` 支持 `28px`），聚焦呈清晰 `--ring` 靛蓝边框与 `2px` 淡外环，不再采用老旧下陷灰槽。
- `Select` 下拉弹层使用 `--popover` 表面、`10px` 圆角与 `--popover-shadow`，选中项右侧配 `--info` 勾号。

### Tabs & Segmented Controls
- 顶栏子切页、`TabsList` 与 `ToggleGroup` 统一采用 `--muted` 轨道（`p-0.5`，`10px` 圆角）+ 激活项微浮卡面（`bg-card` + `shadow-control`，`8px` 圆角）；侧栏底部的 `ThemeSwitch` 采用 `--sidebar-inset` 轨道以适配侧栏底色。

### Banners & Feedback
- **Banner:** 支持通栏顶条（`strip`）与圆角卡片内警示条（`inline`，`8px` 圆角），区分 `info`、`warn`、`fail`、`ok`、`mute` 五类语义；`ErrorBanner` 自动将 `commit_unknown` 归为持久 `warn` 警示，普通失败归为 `fail`。
- **Toast / ConfirmDialog:** 轻提示条基于 Base UI `Toast`（`createToastManager`），仅用于轻量成功回执；高危写操作统一使用非阻塞 `ConfirmDialog`（基于 Base UI `AlertDialog`）。

### Navigation
- 侧栏主导航项高度 `36px`、`10px` 圆角；激活态呈顺滑同色阶胶囊（`bg-accent font-medium text-foreground`），待处理计数展开态为柔和红底微丸、折叠态为右上角紧凑红点。

### Signature Component: Execution Ticket & Docked Workflow Studio
- **Execution Ticket (`PlanDetail`)**：置于 `--inset` 柔和井位中的 `14px` 圆角微浮票据卡，顶部锁定状态徽标、可复制计划编号、标的证券代码（`19px` 等宽）与倒计时胶囊，中部以发丝分隔呈现固定价格/数量/费用三栏井、交易规则、可用资源与完整身份链，底部吸底墨黑主确认按钮与 `--panel-up-shadow`。
- **Docked Graph Studio**：单层 `48px` 顶栏衔接运行态与编辑态；画布节点为 `14px` 圆角 `--card` 浮卡配 `--node-shadow` 与统一 `KindIcon` 区分入口、起点、处理与买卖节点，选中呈中性高对比微环，校验错误呈柔和红环。

## Do's and Don'ts

### Do:
- **Do** 始终使用 `web/src/index.css` 中的语义令牌，保证浅色「Linear Light」与深色「Linear Magic Blue（深靛暮蓝）」同等清晰且满足 AA 对比度。
- **Do** 保持全站文字、金额、代码、倒计时使用本地打包的 Geist + JetBrains Mono 与等宽数字对齐。
- **Do** 将错误、表单校验失败与 `commit_unknown` 持久内联展示在 `Banner` / `ErrorBanner` 中，高危操作一律走非阻塞 `ConfirmDialog`。
- **Do** 让顶栏承载工作区子视图切换，保持单层主导航与清晰双栏/三栏停靠结构，避免页面内部叠放多层工具条或卡片套卡片。

### Don't:
- **Don't** 在圆角卡片、列表行或画布节点的一侧贴彩色竖条或顶条，或给 `ghost` 按钮加常驻边框。
- **Don't** 使用装饰性大面积品牌蓝底框、营销渐变、大留白装饰卡片或联网外部字体请求。
- **Don't** 将「结果未知（`commit_unknown`）」、缺值或未读状态伪装成 `0`、空态或成功。
- **Don't** 使用原生 `<select>`、`<input type="checkbox">`、`<details>`、`title` 或阻塞的 `window.confirm`。
