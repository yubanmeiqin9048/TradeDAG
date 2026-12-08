---
name: 本机交易工作台
description: 面向个人 A 股单账户操作者的瑞士清算白纸桌面执行台（Swiss Clearing Sheet）
colors:
  primary: "#222226"
  primary-hover: "#34343a"
  primary-edge: "#17171a"
  primary-foreground: "#ffffff"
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
  info: "#5e6ad2"
  info-fg: "#4b56c0"
  background: "#f9f9fa"
  sidebar: "#efeff0"
  sidebar-inset: "#e1e1e2"
  sidebar-foreground: "#595960"
  card: "#ffffff"
  popover: "#ffffff"
  inset: "#f3f3f5"
  secondary: "#eeeeef"
  accent: "#e2e2e4"
  foreground: "#222226"
  body: "#3c3c42"
  muted-foreground: "#606068"
  faint: "#6a6a72"
  border: "#e2e2e5"
  border-soft: "#ededef"
  input: "#d6d6da"
  overlay: "#222226"
  dark-background: "#191a23"
  dark-sidebar: "#13131c"
  dark-card: "#21222c"
  dark-popover: "#262733"
  dark-inset: "#161720"
  dark-primary: "#ededf2"
  dark-primary-foreground: "#13131c"
  dark-foreground: "#f1f1f4"
  dark-border: "#2e303e"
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
  card-surface:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
    padding: "16px"
  nav-item-active:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "36px"
---

# Design System: 本机交易工作台

## Overview

**Creative North Star: "Swiss Clearing Sheet"**

本机交易工作台采用无色系、微浮内嵌画布的现代桌面执行台体系（Operate 模式）。浅色模式对标 Linear Light：清润铂灰外框（`#efeff0`）托起低眩光柔雪主画布（`#f9f9fa`）与微浮纯白卡片（`#ffffff`）；深色模式对标 Linear Magic Blue：深靛外轨（`#13131c`）托起沉稳暮蓝主画布（`#191a23`）与微抬升靛灰卡片（`#21222c`），兼顾全天盯盘舒适度与工艺深度。

主操作与激活态全面采用高对比墨黑/纯白反色，彻底退让装饰性品牌色，使 A 股红买、绿卖与琥珀未知警示成为界面上唯一高饱和的语义信号。工作台按个人操盘任务收敛为 3 个核心工作区（盘中执行、策略编排、账户账本）与侧栏底部固定「设置」，明确拒绝老式蓝灰后台、卡片套卡片的重边框堆叠，以及一侧竖条装饰。

**Key Characteristics:**
- **微浮纯白内嵌画布**：浅灰侧栏与微投影圆角主画布自然拉出空间层次，主工作区内部优先采用发丝分隔的无框双栏，避免多层盒子嵌套。
- **墨黑克制主控与精准语义色彩**：按钮、导航激活态、开关与复选框采用无色系墨黑/纯白反色；红色仅用于 A 股买入与高危确认，绿色仅用于卖出与正常状态，琥珀色专用于未知与受限警示。
- **离线自托管锐利字形**：将可变 WOFF2 字体（Geist + JetBrains Mono）直接打包进本地静态产物，解决 Windows 下西文与数字回退发虚问题，同时坚守零外网请求。
- **任务导向 3+1 信息架构**：顶栏内嵌当前工作区子切页，省去多余次级工具条，把垂直视野还给待处理队列、工作流画布与账本明细。

## Colors

全站调色板全部由 `web/src/index.css` 中的语义 CSS 变量驱动，成对维护浅色（Linear Light）与深色（Linear Magic Blue）两套高对比护眼色阶。

### Primary
- **墨黑主控 / 夜间纯白主控** (`--primary` / `--primary-hover` / `--primary-foreground`): 用于主确认按钮与品牌徽标，零装饰性大面积品牌铺色。
- **克制靛蓝强调色** (`--info` / `--info-fg` / `--ring`，对标 Linear `#5e6ad2` / 深色 `#6e79e8`): 作为全站唯一克制的交互强调色，专用于激活态开关（`Switch`）、复选框（`Checkbox`）、键盘聚焦环、实时运行中（`live`）徽标、关键可操作数值（如未分配余额）与页面内动作跳转链接，不侵入导航底色或静态装饰图标。

### Secondary
- **A 股买红** (`--buy` / `--buy-fg`): 专用于买入方向标识与买入执行节点视觉标记。
- **A 股卖绿** (`--sell` / `--sell-fg`): 专用于卖出方向标识与卖出执行节点视觉标记。

### Tertiary
- **正常绿** (`--ok` / `--ok-fg`): 仅以细腻状态圆点（`StatusDot`）表达服务可用、实时连接正常与已核对状态；健康/完成态徽标一律采用中性静谧底色搭配绿色圆点，杜绝满屏绿色胶囊干扰视线。
- **警示琥珀** (`--warn` / `--warn-fg`): 用于 `commit_unknown` 结果未知、服务受限、待补证据与常规倒计时提醒。
- **危险红** (`--destructive` / `--destructive-foreground` / `--fail-fg`): 用于撤单、取消计划、归档等二次确认高危按钮与紧迫倒计时（≤15s）。
- **公式语法色** (`--syntax-*`): 仅用于公式文本编辑器的词法高亮，不参与页面常规 UI 装饰。

### Neutral
- **外框侧栏底色** (`--sidebar` / `--sidebar-inset`): 浅色为清润铂灰（`#efeff0` / `#e1e1e2`），深色为深靛外轨（`#13131c` / `#1d1e28`），稳重托起主工作画布与主题三段切换器。
- **主工作画布与卡片** (`--background` / `--card` / `--popover`): 浅色主画布采用柔雪灰白（`#f9f9fa`）托起纯白卡片（`#ffffff`），深色主画布采用暮蓝靛灰（`#191a23`）逐级抬升至 `#21222c` / `#262733`，避免大片纯白炫光或死黑压抑。
- **柔和井位底色** (`--inset` / `--muted`): 浅色为 `#f3f3f5` / `#eeeeef`，深色为 `#161720` / `#242530`，用于概览指标井位、右侧票据背景区、分段切换轨道与表头，与主画布形成克制清晰的平面层级。
- **文字四阶梯** (`--foreground` / `--body` / `--muted-foreground` / `--faint`): 浅色采用柔墨灰黑（`#222226` → `#6a6a72`），深色采用月白靛灰（`#f1f1f4` → `#8c8d9b`），全阶梯在浅/深底面及井位上均超过 WCAG AA 对比度（`--faint` ≥ 4.6:1）。
- **发丝边框阶梯** (`--border` / `--border-soft` / `--input`): 浅色采用细腻冷灰线（`#e2e2e5` / `#ededef` / `#d6d6da`），深色采用沉稳靛灰线（`#2e303e` / `#252632` / `#383a4a`），层次清晰不喧宾夺主。

### Named Rules
**The Achromatic Chrome Rule.** 导航、主按钮、分段切换与普通选中态一律使用中性黑白灰阶，交互激活态（开关、复选框、聚焦环）与关键可操作数值采用单一克制靛蓝强调色；健康/完成状态以中性底色 + 细腻圆点克制呈现，把高饱和色彩严格留给 A 股买卖方向与真正的警示/失败状态。

**The Semantic Token Only Rule.** 组件层只引用语义令牌，严禁硬编码十六进制色值或 `white/`、`black/` 透明叠加。

**The Honest Unknown Rule.** 「未知」（`commit_unknown`、缺值、未读）绝不伪装成 `0` 或成功，必须使用 `warn` / `mute` 语义并持久内联可见。

## Typography

**Display / Headline & Body Font:** Geist (本地可变 WOFF2，中文回退 PingFang SC / Microsoft YaHei UI / Noto Sans SC)
**Mono Font:** JetBrains Mono (本地可变 WOFF2，回退 Cascadia Mono / Consolas)

**Character:** 干净、锐利、零外网依赖的现代桌面排版体系；全局启用 `font-variant-numeric: tabular-nums`，确保秒级刷新倒计时、价格、股数、金额与北京时间严格纵向对齐。

### Hierarchy
- **Headline** (`600`, `17px`, line-height `1.3`, tracking `-0.02em`): 顶栏工作区主标题（盘中执行 / 策略编排 / 账户账本 / 设置）。
- **Detail Headline** (`600`, `19px–20px`, tracking `-0.02em`): 右侧票据详情的标的证券代码与大号倒计时、顶部关键计数指标。
- **Title** (`600`, `13px`, line-height `1.375`): 面板与卡片标题、对话框标题（`15px`）。
- **Body** (`400`, `13px`, line-height `1.5`): 默认正文、说明与队列主行。
- **Label** (`500`, `11px`, line-height `1.45`): 徽标、辅助时间、表头与表单提示。
- **Mono** (`500–600`, `12px–14px`, `tabular-nums`): 证券代码、计划/原单/轮次编号、十进制金额与公式代码。

### Named Rules
**The Tabular Lock Rule.** 所有价格、金额、股数、百分比、编号与倒计时均采用等宽数字，秒级更新零横向抖动。

**The Readable Read-Only Rule.** 只读字段以清晰纯文本或键值行呈现，严禁塞入低对比度的禁用输入框。

## Layout

系统面向 Windows 宽屏桌面（1920px+）及半屏并排券商终端场景（≤1080px 自动收折侧栏，≤1024px 详情转侧滑抽屉）：

- **全局应用壳（`Shell`）**：左侧 `220px` 浅灰外轨（可折为 `56px` 图标轨）承载 3 个核心工作区（盘中执行 / 策略编排 / 账户账本）与底部「设置」+ 主题切换；右侧留 `8px` 外缘托起 `12px` 圆角微浮纯白主画布（窄屏自动铺满不浪费宽度）。
- **单层顶栏（`52px`）**：左侧展示工作区标题、内嵌分段子视图切换（如 `工作流 | 公式库`、`交易单元 | 原单与核对 | 未分配资产`、`插件与终端 | 交易费率 | 数据备份`）与交易时段徽标；右侧展示单一运行诊断胶囊、日期与等宽北京时间。
- **盘中执行（默认首屏）**：主画布内无外层套卡，左栏上方为 3 格紧凑实时概览条与单行分段筛选条，下方为无框高密度队列；右栏为柔和井位托起的 `424px` 票据式执行详情卡。
- **策略编排（工作流 + 公式）**：工作流编辑态采用无遮挡三栏停靠布局（`204px` 节点面板 | 全出血画布 | `384px` 属性检查器），不再用磨砂浮岛遮盖节点；节点公式选择旁提供直达公式编辑的快捷入口；公式页采用左列表 + 右柔和井位编辑区无框双栏。
- **账户账本与设置**：账本顶部保留清晰双口径账户概览条，下方按顶栏切页切换交易单元、原单核对与未分配资产；设置页统一收口插件与终端、A 股交易费率与数据备份。

## Elevation & Depth

采用 **「浅灰外框 + 微浮主画布 + 细腻控件微阴影」** 的现代分层策略：

- **微阴影建立触感与主次**：主内嵌画布、右侧票据卡与通用卡片使用极克制的 `--surface-shadow`；按钮、输入框、下拉触发器与分段激活态使用 `--control-shadow`，告别死板重边框。
- **浮层深度分层**：弹出菜单、气泡、对话框、侧滑抽屉与轻提示条统一使用 `--popover-shadow`，模态层搭配 `--scrim` 与微模糊。

### Shadow Vocabulary
- **Surface Shadow** (`--surface-shadow`): 用于主内嵌画布、票据详情卡与独立业务卡片。
- **Control Shadow** (`--control-shadow`): 用于主/次按钮、输入框、下拉框与激活态导航/分段标签。
- **Popover / Modal Shadow** (`--popover-shadow`): 用于 `Popover`、`DropdownMenu`、`Select`、`Dialog`、`AlertDialog`、`Sheet` 与 `Toast`。
- **Node Shadow** (`--node-shadow` / `--node-shadow-hover`): 用于工作流画布节点卡的静息与悬停轻抬升。

### Named Rules
**The Quiet Elevation Rule.** 绝不在静态圆角卡片或节点一侧贴彩色竖条或顶条（不使用单侧色条装饰），层次统一由面差、发丝边框与细腻微阴影表达。

## Shapes

圆角以 `--radius: 0.625rem` (`10px`) 为基准派生四级同心体系：
- **微圆角 (`6px`)**：徽标、表单内嵌小标签与紧凑操作按钮。
- **控件圆角 (`8px`)**：按钮、输入框、下拉选择器、导航项与分段标签。
- **容器圆角 (`10px–12px`)**：主内嵌画布（`12px`）、业务卡片、票据详情卡与浮层。
- **模态圆角 (`14px`)**：`Dialog`、`AlertDialog` 与空状态图标容器。
- **全圆角 (`9999px`)**：仅用于状态圆点、计数微丸、运行状态胶囊与 `Switch` 开关。

## Components

全部交互控件基于 Radix UI 原语统一封装，过渡控制在 `150ms` 内，尊重 `prefers-reduced-motion: reduce`。

### Buttons
克制触感、带细腻微阴影，基于 Radix `Slot` 支持 `asChild`。
- **Primary:** 墨黑实底（深色为纯白）+ 反色文字 + `--control-shadow`。
- **Secondary:** 纯白卡面 + 发丝边框 + `--control-shadow`，悬停切换柔和中性底。
- **Ghost:** 透明无边框，悬停浮现柔和灰底与高对比文字，绝不常驻灰框。
- **Danger:** 危险红实底 + 纯白文字（`--destructive-foreground`），仅用于高危确认动作。

### Inputs & Selects
- 纯白表面（深色为炭黑）+ 细腻 `--input` 边框 + `--control-shadow`，聚焦呈清晰 `--ring` 边框与极淡外环，不再采用老旧下陷灰槽。

### Tabs & Segmented Controls
- 统一采用 `--muted` 轨道（`p-0.5 rounded-lg`）+ 激活项纯白微浮卡（`bg-card shadow-control`），全站筛选条、顶栏子视图与主题切换保持完全一致的交互语汇。

### Navigation
- 侧栏主导航项高度 `36px`、`8px` 圆角；激活态呈顺滑同色阶胶囊（`bg-accent font-medium text-foreground`，浅色 `#e2e2e4` / 深色 `#2c2d38`），待处理计数采用柔和红底胶囊。

### Signature Component: Ticket Detail & Docked Workflow Studio
- **Execution Ticket (`PlanDetail`)**：置于柔和井位中的纯白圆角票据卡，顶部锁定状态徽标、标的证券代码与大号倒计时，中部以发丝分隔呈现固定价格/股数/费用、可用资源与完整身份链，底部吸底墨黑主确认按钮。
- **Docked Graph Studio**：无遮挡停靠式节点面板、点阵画布与属性检查器，节点卡以统一 `KindIcon` 区分入口、起点、处理与买卖节点，选中呈中性高对比微环。

## Do's and Don'ts

### Do:
- **Do** 始终使用 `web/src/index.css` 中的语义令牌，保证浅色「瑞士白纸」与深色「中性炭黑」同等清晰。
- **Do** 保持全站文字、金额、代码、倒计时使用本地打包的 Geist + JetBrains Mono 与等宽数字对齐。
- **Do** 将错误、表单校验失败与 `commit_unknown` 持久内联展示在 `Banner` / `ErrorBanner` 中，高危操作一律走非阻塞 `ConfirmDialog`。
- **Do** 让顶栏承载工作区子视图切换，避免页面内部叠放多层工具条或卡片套卡片。

### Don't:
- **Don't** 在圆角卡片、列表行或画布节点的一侧贴彩色竖条或顶条，或给 `ghost` 按钮加常驻边框。
- **Don't** 使用装饰性蓝色底框、营销渐变、大留白装饰卡片或联网外部字体请求。
- **Don't** 将「结果未知（`commit_unknown`）」、缺值或未读状态伪装成 `0`、空态或成功。
- **Don't** 使用原生 `<select>`、`<input type="checkbox">`、`<details>`、`title` 或阻塞的 `window.confirm`。
