---
name: 本机交易工作台
description: 面向个人 A 股单账户操作者的精密可追溯执行台（Linear + Vercel/shadcn 标杆）
colors:
  primary: "#2563eb"
  primary-hover: "#1d4ed8"
  primary-edge: "#1d4ed8"
  primary-foreground: "#ffffff"
  buy: "#dc2626"
  sell: "#16a34a"
  ok: "#16a34a"
  ok-fg: "#15803d"
  warn: "#d97706"
  warn-fg: "#b45309"
  destructive: "#dc2626"
  fail-fg: "#b91c1c"
  info: "#2563eb"
  background: "#f3f5f8"
  sidebar: "#e9edf2"
  sidebar-inset: "#e0e5ec"
  sidebar-foreground: "#2b3340"
  card: "#ffffff"
  popover: "#ffffff"
  inset: "#f6f8fa"
  secondary: "#eef1f5"
  accent: "#e2e7ee"
  foreground: "#111827"
  body: "#374151"
  muted-foreground: "#556070"
  faint: "#6b7485"
  hint: "#3f5a82"
  border: "#d6dce5"
  border-soft: "#e5e9ef"
  input: "#c3cbd7"
  overlay: "#0f172a"
  dark-background: "#161b24"
  dark-sidebar: "#11151c"
  dark-card: "#1e2430"
  dark-popover: "#262d3b"
  dark-inset: "#191e28"
  dark-primary: "#3b82f6"
  dark-foreground: "#eef1f5"
  dark-border: "#323b4c"
typography:
  headline:
    fontFamily: "Inter, Microsoft YaHei UI, PingFang SC, Noto Sans SC, system-ui, sans-serif"
    fontSize: "17px"
    fontWeight: 600
    lineHeight: 1.3
  title:
    fontFamily: "Inter, Microsoft YaHei UI, PingFang SC, Noto Sans SC, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.375
  body:
    fontFamily: "Inter, Microsoft YaHei UI, PingFang SC, Noto Sans SC, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "tnum"
  label:
    fontFamily: "Inter, Microsoft YaHei UI, PingFang SC, Noto Sans SC, system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 500
    lineHeight: 1.45
    letterSpacing: "0.02em"
  mono:
    fontFamily: "JetBrains Mono, Cascadia Mono, Consolas, ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.4
    fontFeature: "tnum"
rounded:
  sm: "5px"
  md: "7px"
  lg: "9px"
  xl: "13px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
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
    backgroundColor: "{colors.secondary}"
    textColor: "{colors.body}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  button-secondary-hover:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.foreground}"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.muted-foreground}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  button-danger:
    backgroundColor: "{colors.destructive}"
    textColor: "{colors.primary-foreground}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "32px"
  input-field:
    backgroundColor: "{colors.inset}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "32px"
  card-surface:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
    padding: "16px"
  badge-mute:
    backgroundColor: "{colors.secondary}"
    textColor: "{colors.muted-foreground}"
    rounded: "{rounded.sm}"
    padding: "0 6px"
    height: "20px"
  nav-item-active:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "34px"
---

# Design System: 本机交易工作台

## Overview

**Creative North Star: "The Precision Execution Desk"**

本机交易工作台位于外部策略选股与券商交易终端之间，是一套以「透明、可追溯、秒级确定性」为核心的桌面操作界面（Operate 模式）。在视觉与交互品质上，本系统以 **Linear**（高密度信息架构、极致响应、克制的冷灰/深石板色阶与全键盘友好交互）和 **Vercel Dashboard / shadcn**（清晰的 1px 结构边界、优雅无闪烁的浅/深双主题、基于 Radix UI 的一致交互原语）为标杆。

工作台服务于 Windows 宽屏（1920px 及以上）上的竞价盯盘、盘中巡检与盘后核对：打开即回答「现在要我做什么」，每一笔动钱动作都绑定清晰的身份链、绝对截止时间与凭证状态。视觉上坚持冷静、严谨、高密度、一眼明确；明确拒绝消费级营销渐变、大留白装饰卡片、拟物炫光，以及任何将「未知（`commit_unknown` / 缺值 / 未读）」伪装成 0 或成功的误导性表达。

**Key Characteristics:**
- **Linear 级紧凑密度与视口锁定**：主壳固定 `216px` 侧栏与 `60px` 顶栏，核心业务页采用视口锁定双栏（`h-full overflow-hidden`）与局部分栏滚动，避免上下文在高频切换中丢失。
- **Vercel / shadcn 风格语义原语**：全部交互控件统一基于 Radix UI 封装（`Dialog`、`AlertDialog`、`Sheet`、`Popover`、`DropdownMenu`、`Select`、`Tabs`、`ToggleGroup`、`Tooltip`、`Toast`），零原生粗糙控件（`<select>`、`<details>`、`title`、`window.confirm`）。
- **浅 / 深双主题同等一等公民**：遵循「行业标准面板（canon-r2）」全语义令牌架构，由 `web/public/theme-init.js` 在首屏前同步应用 `<html class="dark">` 与 `color-scheme`，零闪烁、跨标签页同步。
- **如实表达风险与未知**：交易失败、表单校验与 `commit_unknown` 持久停留在页面内联 `Banner` / `ErrorBanner`；瞬时 `Toast` 仅承载轻量成功回执；高风险与不可逆操作强制经过非阻塞 `ConfirmDialog`。

## Colors

调色板采用功能直觉语义命名，全部色彩均通过 `web/src/index.css` 中的 CSS 自定义属性定义，并成对维护浅色（冷灰账纸体系）与深色（深夜石板体系）两套对比度经校验的色阶。

### Primary
- **指令钴蓝** (`--primary`: `#2563eb` 浅 / `#3b82f6` 深；悬停 `--primary-hover`: `#1d4ed8` 浅 / `#4f8ff7` 深；描边 `--primary-edge`: `#1d4ed8` 浅 / `#2563eb` 深): 用于主确认按钮、焦点环（`--ring`）、当前选中导航项/列表项左边框强调、活动开关与选中连线。
- **信息蓝** (`--info`: `#2563eb` 浅 / `#60a5fa` 深): 用于运行中（`live`）状态圆点/徽标、数据起点节点图标与跳转链接。

### Secondary
- **A 股买红** (`--buy`: `#dc2626` 浅 / `#ef4444` 深): 专用于买入方向标识、买入计划详情卡顶色条与工作流买入节点左侧色条/图标。
- **A 股卖绿** (`--sell`: `#16a34a` 浅 / `#22c55e` 深): 专用于卖出方向标识、卖出计划详情卡顶色条与工作流卖出节点左侧色条/图标。

### Tertiary
- **正常绿** (`--ok`: `#16a34a` / `#22c55e`；状态字 `--ok-fg`: `#15803d` / `#4ade80`): 用于服务可用、已核对、校验通过与成功提示。
- **警示琥珀** (`--warn`: `#d97706` / `#f59e0b`；状态字 `--warn-fg`: `#b45309` / `#fbbf24`): 用于服务受限、待补证据、`commit_unknown` 未知状态、触发入口节点与临近截止倒计时。
- **故障/危险红** (`--destructive`: `#dc2626`；状态字 `--fail-fg`: `#b91c1c` / `#fca5a5`): 用于撤单/归档等危险按钮、失败轮次、图校验错误描边与错误横幅。
- **公式语法高亮色** (`--syntax-function`、`--syntax-field`、`--syntax-parameter`、`--syntax-keyword`、`--syntax-output`、`--syntax-variable`、`--syntax-string`、`--syntax-number`): 浅色主题取深饱和色（如 `#0369a1`、`#047857`、`#b45309`），深色主题取高明度柔和色（如 `#38bdf8`、`#34d399`、`#fcd34d`），仅用于公式编辑器与语法速查。

### Neutral
- **冷灰账纸 / 深夜石板背景** (`--background`: `#f3f5f8` 浅 / `#161b24` 深): 页面主画布底色。
- **侧栏底色** (`--sidebar`: `#e9edf2` 浅 / `#11151c` 深；内嵌块 `--sidebar-inset`: `#e0e5ec` / `#0d1119`): 略深于主背景，稳住左侧导航视觉锚点。
- **纯白卡片 / 深蓝灰面板** (`--card`: `#ffffff` 浅 / `#1e2430` 深；浮层 `--popover`: `#ffffff` / `#262d3b`): 数据卡片、右侧详情与悬浮面板底色；深色模式下相邻层级明度逐级抬升（侧栏 < 背景 < 内嵌 < 卡片 < 浮层）。
- **内嵌槽位底色** (`--inset`: `#f6f8fa` 浅 / `#191e28` 深): 输入框、代码/公式区、确认弹窗明细块与粘性表尾底色。
- **次级与悬停底** (`--secondary`: `#eef1f5` / `#283041`；`--accent`: `#e2e7ee` / `#2a3346`；极淡叠加 `--overlay`: `#0f172a` / `#ffffff`): 悬停、表头与分段轨道统一用 `bg-overlay/[.02]`～`[.07]`，禁止硬编码 `white/` 或 `black/`。
- **文字四阶梯** (`--foreground`: `#111827` / `#eef1f5`；`--body`: `#374151` / `#d6dbe3`；`--muted-foreground`: `#556070` / `#a7b0bf`；`--faint`: `#6b7485` / `#8a94a6`): 形成清晰的主标题、正文、次要说明与辅助时间戳层级。
- **结构边框三阶梯** (`--border`: `#d6dce5` / `#323b4c`；`--border-soft`: `#e5e9ef` / `#2a3241`；`--input`: `#c3cbd7` / `#414c61`): 卡片与分栏用 `--border`，表行/内部区块用 `--border-soft`，可编辑表单控件边框用更高对比的 `--input`。

### Named Rules
**The Semantic Token Only Rule.** 组件层只引用语义令牌（`bg-card`、`text-warn-fg`、`bg-overlay/[.04]`），严禁硬编码十六进制色值、Tailwind 默认色板色号或 `white/`、`black/` 透明叠加，确保浅/深两套主题始终同等可读。

**The A-Share Direction Rule.** 买入一律用 `--buy`（红）、卖出一律用 `--sell`（绿），与国内 A 股交易终端保持直觉一致；高危操作（归档、删除、撤单）使用 `--destructive` 并搭配图标与文字，不单靠红色区分。

**The Honest Unknown Rule.** 「未知」永不借用成功绿或中性零值伪装：无状态、未读取或 `commit_unknown` 必须分别使用 `mute` / `warn` 语义配明确中文说明。

## Typography

**Display / Headline Font:** Inter, `"Microsoft YaHei UI"`, `"PingFang SC"`, `"Noto Sans SC"` (with `system-ui, sans-serif`)
**Body Font:** Inter, `"Microsoft YaHei UI"`, `"PingFang SC"`, `"Noto Sans SC"` (with `system-ui, sans-serif`)
**Label / Mono Font:** `"JetBrains Mono"`, `"Cascadia Mono"`, Consolas (with `ui-monospace, monospace`)

**Character:** 纯本机字体栈（不从外网加载字体），兼顾西文数字锐利度与中文高密度小字号清晰度；全局开启 `font-variant-numeric: tabular-nums`，保证价格、金额、股数、倒计时与北京时刻纵向严格对齐、秒级刷新时不抖动。全站最小字号为 `11px`（`--text-2xs`）。

### Hierarchy
- **Headline** (`600`, `17px`, line-height `1.3`): 顶栏当前模块主标题（如「待处理」「工作流」），全页仅一处，不与内容区争夺高度。
- **Title** (`600`, `15px` 弹窗/抽屉标题 / `12.5px` 卡片标题, line-height `1.375`): `DialogTitle`、`SheetTitle` 与 `CardHeader` 标题；卡片头单行副说明使用 `11px` `--faint` 并单行截断。
- **Body** (`400`, `13px`, line-height `1.5`, `tabular-nums`): 全局默认阅读正文与说明文案。
- **UI Control** (`500`–`600`, `12px`, line-height `1.4`): 按钮、输入框、下拉项、菜单项、导航链接与表格单元格。
- **Label** (`500`–`600`, `11px` / `0.6875rem`, line-height `16px`): 徽标、侧栏分组标题（字距 `0.12em`）、时间戳、表单辅助提示与气泡文案。
- **Mono** (`500`–`600`, `12px`–`13.5px`, `tabular-nums`): 北京时钟（`13.5px`、`tracking-wide`）、证券代码、计划/原单/修订编号、精确十进制金额与公式表达式。

### Named Rules
**The Tabular Lock Rule.** 所有时间、倒计时、价格、金额、百分比与编号列均使用等宽数字（全局 `tabular-nums`，代码与标识配 `font-mono`），确保每秒刷新或队列重排时视觉零横向抖动。

**The Readable Read-Only Rule.** 只读字段展示为纯文本或等宽键值行，绝不用 `disabled` 输入框（45% 透明度导致盘中辨认困难）。

## Layout

系统面向 Windows 宽屏桌面（最小安全视口宽度 `1180px`，主工作宽度 `1920px+`），采用 **Linear 风格视口锁定应用壳**（`html, body, #root` 全高 `100%`）：

- **全局应用壳（`Shell`）**：左侧固定 `216px` 导航侧栏（品牌头 + 6 大核心模块 + 底部外观切换与本机安全提示）；右侧上方固定 `60px` 顶栏（页名、交易时段徽标、北京日期、交互式服务状态条与北京时钟）；下方 `<main>` 占满剩余全部视口高度。
- **标准列表 + 详情双栏**：待处理（右栏固定 `400px`）、交易单元（左栏 `336px` + 顶部账户概览条）、执行与核对（左栏 `340px`）、公式库（左栏 `336px` + 右栏吸底保存坞）均采用 `h-full overflow-hidden` 视口锁定布局，左右两栏各自独立滚动，确保主队列与详情永不同步滚丢。
- **非对称运维双栏（系统页）**：左侧 7 列独立滚动承载连接凭据与交易终端设置，右侧 5 列上侧固定服务体检卡、下侧独立滚动备份列表；不再重复堆叠顶栏已有的服务状态 KPI。
- **全出血工作流画布**：去除外层卡片嵌套，画布铺满主工作区；运行态配可折叠顶部的触发入口控制坞、底部 `44px` 管线漏斗横条、右侧可收起 `276px` 轮次时间轴及宽屏滑出抽屉（`min(780px, 88vw)`）；编辑态固定 `44px` 草稿工具条、左侧悬浮节点面板岛与右侧按需浮现的 `400px` 属性检查器。
- **间距节律**：严格遵守 `4px` 基数网格——紧凑控件间距 `4px`–`8px`（`gap-1` / `gap-2`），卡片与面板内边距 `12px`–`16px`（`px-3`～`px-4`），顶栏与抽屉头部横向留白 `20px`–`24px`（`px-5`～`px-6`），画布节点坐标按 `8px` 网格吸附。

## Elevation & Depth

采用 **「扁平色阶分层 + 浮层克制阴影」** 策略（对齐 Linear 与 Vercel Dashboard）：

- **静态层级靠色阶与 1px 边框建立**：页面内卡片、侧栏、列表与内嵌槽位在静息状态下**完全扁平（无投影）**，依靠 `1px solid var(--border)` 与相邻面的清晰明度差（浅色：`#e9edf2` 侧栏 / `#f3f5f8` 页面 / `#f6f8fa` 内嵌 / `#ffffff` 卡片；深色：`#11151c` 侧栏 / `#161b24` 页面 / `#191e28` 内嵌 / `#1e2430` 卡片）拉开结构层次。
- **阴影仅属于瞬态浮层**：只有脱离文档流的浮层（`Popover`、`DropdownMenu`、`SelectContent`、`Tooltip`、`Dialog`、`AlertDialog`、`Sheet`、`Toast`）使用 `--popover-shadow` 与 `--popover` 表面；模态弹窗与抽屉叠加 `--scrim` 遮罩及 `backdrop-blur-[2px]`。

### Shadow Vocabulary
- **Popover / Modal Shadow** (`--popover-shadow`: 浅色 `0 8px 24px rgb(15 23 42 / 0.14)`，深色 `0 8px 24px rgb(0 0 0 / 0.45)`): 用于所有弹出菜单、气泡提示、模态框、右侧抽屉与轻提示条。
- **Modal Scrim** (`--scrim`: 浅色 `rgb(15 23 42 / 0.42)`，深色 `rgb(0 0 0 / 0.58)`): 搭配 `2px` 背景微模糊，压暗底层而不彻底遮断盘面余光。
- **Selected List Accent** (左侧 `2px`–`3px` 主色内阴影或 `ring-1 ring-primary/20 ring-inset`): 用于侧栏当前路由与左栏选中记录，不引入外扩光晕。

### Named Rules
**The Flat-at-Rest Rule.** 静态页面卡片、列表项、KPI 块与按钮严禁添加常驻外投影；层次感由 1px 细腻边框与背景/卡片色差承担，阴影只留给浮层。

## Shapes

圆角由根令牌 `--radius: 0.5625rem` (`9px`) 派生出严谨的四级嵌套梯队，使容器与内部子控件保持同心视觉收口：

- **微圆角 (`--radius-sm` = `5px`)**：状态徽标 `Badge`、计数角标、复选框（`4px`）与密集代码芯片。
- **控件圆角 (`--radius-md` = `7px`)**：按钮 `Button`、输入框 `Input`、下拉触发器 `SelectTrigger`、导航项、`TabsTrigger` 与内联 `Banner`。
- **容器圆角 (`--radius-lg` = `9px`)**：卡片 `Card`、浮层 `Popover`、`DropdownMenu`、`TabsList`、`Toast` 与确认弹窗明细块。
- **模态圆角 (`--radius-xl` = `13px`)**：`DialogContent`、`AlertDialogContent` 与空态图标容器。
- **全圆角 (`9999px`)**：仅用于状态圆点、`Switch` 开关轨道/滑块与 `Progress` 进度条，不把常规按钮做成胶囊形。
- **语义顶/侧色条**：详情卡片顶部与工作流节点左侧使用 `2px`–`3px` 语义色条标识操作或节点类别（入口琥珀、起点蓝、处理中性、买入红、卖出绿），一眼扫清属性而不污染卡片正文底色。

## Components

所有组件贯彻 **「精密克制 · 紧凑高密度（Linear + shadcn 风格）」**：控件高度紧凑（`28px` / `32px` / `36px`），悬停反馈克制（仅做色彩或 `overlay` 3%–6% 微叠加与边框提亮，过渡 `150ms` 内完成），不做弹性位移；全面尊重 `prefers-reduced-motion: reduce`。

### Buttons
克制锐利、无投影、紧凑三档高度，基于 Radix `Slot` 支持 `asChild` 多态组合。
- **Shape:** 控件圆角 (`7px` / `rounded-md`)，`1px` 实线边框，内含 `14px` 图标与 `6px` 间距。
- **Sizes:** `sm` (`28px` 高，`px-2.5`，`11px`)、`md` 默认（`32px` 高，`px-3`，`12px`）、`lg` (`36px` 高，`px-4`，`12.5px`)。
- **Primary:** `--primary` 背景 + `--primary-edge` 边框 + `--primary-foreground` 半粗体字；悬停切换 `--primary-hover`。
- **Secondary:** `--secondary` 背景 + `--border` 边框 + `--body` 文字；悬停切换 `--accent`。
- **Ghost:** 透明底 + `--border` 边框 + `--muted-foreground` 文字；悬停边框提亮至 `--input`、文字切至 `--foreground`。
- **Danger:** `--destructive` 背景 + `--destructive/80` 边框 + 白色半粗体字；仅用于撤单、归档、清除凭据等二次确认动作。
- **Focus / Disabled:** 键盘聚焦显示 `2px` `--ring` 外轮廓（偏移 `2px`）；禁用降透明度至 `45%` 且关闭指针事件，**但不可用原因必须同步写在卡片正文内，不能只藏在 `Tip` 中**。

### Chips & Badges
紧凑信息标签，用低饱和度语义底色 + 细腻同色边框 + 高对比状态字保证浅深主题清晰可读。
- **Style:** `20px` 高，`5px` 圆角（`rounded-[5px]`），`1px` 边框，`6px` 水平内边距，`11px` 中等字重，可选 `5px` 同色实心圆点（`dot`）。
- **Tones (5 种语义):** `live`（`primary/10` 底 + `info` 字）、`ok`（`ok/10` 底 + `ok-fg` 字）、`warn`（`warn/10` 底 + `warn-fg` 字）、`fail`（`destructive/15` 底 + `fail-fg` 字）、`mute`（`overlay/3%` 底 + `muted-foreground` 字）。

### Cards / Containers
扁平清晰的业务容器，拒绝多层卡片套卡片。
- **Corner Style:** 容器圆角 (`9px` / `rounded-lg`)。
- **Background:** `--card`（浅 `#ffffff` / 深 `#1e2430`），内部子表或明细区用 `--inset`。
- **Shadow Strategy:** 静息无阴影，靠 `1px solid var(--border)` 界定边界。
- **Header (`CardHeader`):** 固定 `48px` 高，`16px` 左右内边距，底部 `1px` 分隔线；左侧为 `12.5px` 半粗标题 + 单行截断的 `11px` `--faint` 副说明，右侧为附注或操作组。

### Inputs / Fields & Selects
高密度表单原语，统一使用内嵌槽位底色以区别于外层卡片。
- **Style:** `32px` 高（紧凑型 `Select` 为 `28px`），`7px` 圆角，`1px solid var(--input)` 边框，`--inset` 背景，`10px` 水平内边距，`12px` `--foreground` 正文与 `--faint` 占位符。
- **Focus:** 边框切换 `--primary`（`Select` 辅以 `1px` `--ring` 内环），平滑过渡 `150ms`。
- **Controls:** 复选框 `Checkbox`（`16px`、`4px` 圆角）、开关 `Switch`（`36×20px` / `28×16px` 胶囊）、分段控件 `Tabs` / `ToggleGroup`（`overlay/5%` 轨道 + 选中项 `--card` 底与 `1px` 边框）均基于 Radix 封装，支持方向键漫游焦点。

### Navigation
稳定低干扰的左侧主导航与常驻信息顶栏。
- **Sidebar (`216px`):** `--sidebar` 底色 + 右侧 `1px` 边框；导航项 `34px` 高、`7px` 圆角、`10px` 横向内边距、`15px` 线性图标（`strokeWidth={1.7}`）。悬停使用 `bg-overlay/[.03]`；当前路由项采用 `bg-primary/12` + `ring-1 ring-primary/20 ring-inset` + `--info` 图标高亮；待处理数量使用 `warn` 语义角标。
- **Top Bar (`60px`):** 左侧展示模块标题、实时交易时段 `Badge` 与北京日期；右侧为交互式服务状态条（点击任一项弹出 `Popover` 查看完整脱敏原因、最近检查时间与就地「立即检查」）及等宽北京时钟。

### Banners, Dialogs, Sheets & Toasts
按信息持久度与风险级别严格分层的信息载体。
- **Inline Banner / ErrorBanner:** `strip` 通栏顶条（`py-1.5 px-4`）或 `inline` 圆角警示条（`7px` 圆角、`px-3 py-2`）；所有接口失败、表单报错与 `commit_unknown` 必须持久化显示于此，绝不自动消失。
- **ConfirmDialog (`AlertDialog`) & Dialog:** `13px` 圆角，`--card` 底色，`--popover-shadow` 阴影，`20px` 内边距，`--scrim` 背景遮罩；非阻塞设计，不冻结盘中倒计时与 SSE 事件流。
- **Sheet (宽屏右侧抽屉):** 宽度 `min(780px, 88vw)`，从右侧 `200ms` 滑出，承载节点成员明细、资产归属、券商补录证据等宽表与多步操作；打开时默认聚焦抽屉容器避免误触发首个 `Tip`。
- **Toast (`Toaster`):** 右下角（`right-5 bottom-5`），`320px` 宽，最多叠放 4 条，默认 `3.5s` 自动消失，仅用于保存、复制、授权、触发与查询完成等瞬时回执。

### Signature Component: Workflow Node & Pipeline
工作流全出血画布与节点卡片是本系统的标志性组件。
- **Node Card (`172×56px`):** 扁平 `--card` 卡片配左侧语义色条与 `28×28px` 类别图标块（`KindIcon`：入口琥珀、起点蓝、处理中性、买入红、卖出绿），画布、节点面板、检查器与节点结果抽屉共享同一套视觉编码与摘要文案。
- **Edges & Validation:** 贝塞尔方向连线（数据线 `--muted-foreground`，启动虚线 `--warn`，选中 `--primary`，校验错误 `--destructive`）；节点坐标按 `8px` 吸附且与图结构指纹解耦，拖动布局不触发闪烁或重复请求。

## Do's and Don'ts

### Do:
- **Do** 始终使用语义令牌（如 `--primary`、`--card`、`--warn-fg`、`bg-overlay/[.04]`），保证浅色「冷灰账纸」与深色「深夜石板」两套主题同等清晰。
- **Do** 保持静态界面扁平，通过 `1px` 边框与相邻面明度差建立层级，仅在 `Popover`、`Dialog`、`Sheet`、`Toast` 等浮层使用 `--popover-shadow`。
- **Do** 对所有数值、金额、代码、编号与北京时刻应用等宽数字对齐（`tabular-nums` / `font-mono`），避免秒级刷新时产生横向跳动。
- **Do** 对撤单、取消计划、归档、授权提交、清除凭据等高风险或不可逆操作使用非阻塞 `ConfirmDialog`，并附带完整标的与编号明细。
- **Do** 将按钮不可用的原因直接写在卡片或底栏正文内，并将所有接口错误与 `commit_unknown` 持久展示在 `Banner` / `ErrorBanner` 中。
- **Do** 使用统一封装的 Radix UI 原语（`Select`、`Checkbox`、`Switch`、`Tabs`、`ToggleGroup`、`Collapsible`、`Tip`、`ConfirmDialog`）以保证键盘导航与无障碍体验。

### Don't:
- **Don't** 使用消费级营销渐变、大留白装饰卡片、拟物炫光或弹性位移特效。
- **Don't** 将「结果未知（`commit_unknown`）」、缺值或未读状态伪装成 `0`、空态或成功；必须如实保留并高亮警示。
- **Don't** 在组件代码中硬编码十六进制颜色、Tailwind 默认色板色号或 `white/`、`black/` 透明叠加。
- **Don't** 使用浏览器原生 `<select>`、`<input type="checkbox">`、`<details>`、`title` 属性或阻塞事件流的 `window.confirm`。
- **Don't** 将只读数据放进 `disabled` 输入框中展示，或用自动消失的 `Toast` 作为错误/未知结果的唯一反馈手段。
- **Don't** 在已有顶栏服务状态条或卡片内嵌套多余外层卡片与重复 KPI 条，浪费盘中关键视口高度。
