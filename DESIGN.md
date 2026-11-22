---
name: 交易工作台
description: 本机 A 股工作流运行台与交易台账的桌面设计系统。
colors:
  operable-blue: "#2563eb"
  pressed-cobalt: "#1d4ed8"
  selection-wash: "#eff4ff"
  on-primary: "#ffffff"
  desk-gray: "#f4f5f7"
  panel-white: "#ffffff"
  recessed-gray: "#f9fafb"
  ink: "#1f2937"
  ink-secondary: "#344054"
  quiet-text: "#667085"
  quiet-text-strong: "#5f6b7a"
  rule-gray: "#e4e7ec"
  rule-strong: "#d0d5dd"
  settled-green: "#067647"
  settled-wash: "#ecfdf3"
  attention-amber: "#b54708"
  attention-wash: "#fffaeb"
  breach-red: "#b42318"
  breach-wash: "#fef3f2"
  info-blue: "#175cd3"
  info-wash: "#eff8ff"
  positions-violet: "#7f56d9"
  set-teal: "#0e9384"
  filter-orange: "#dc6803"
  sort-violet: "#6941c6"
  take-slate: "#475467"
  unknown-outline: "#fda29b"
typography:
  display:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, system-ui, sans-serif"
    fontSize: "20px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.02em"
  headline:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, system-ui, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.01em"
  title:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 600
    lineHeight: 1.4
  body:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.45
  table:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.4
  label:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, system-ui, sans-serif"
    fontSize: "10px"
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: "0.04em"
  numeric:
    fontFamily: "Bahnschrift, Microsoft YaHei UI, Segoe UI, sans-serif"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.2
    fontFeature: "tnum"
  code:
    fontFamily: "Cascadia Mono, Consolas, ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.55
rounded:
  md: "6px"
  lg: "8px"
  pill: "999px"
spacing:
  xxs: "4px"
  xs: "6px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  2xl: "24px"
  3xl: "32px"
components:
  button-primary:
    backgroundColor: "{colors.operable-blue}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "30px"
  button-primary-hover:
    backgroundColor: "{colors.pressed-cobalt}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "30px"
  button-secondary:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.ink-secondary}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "30px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.quiet-text}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "30px"
  button-danger:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.breach-red}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "30px"
  input-field:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "0 9px"
    height: "30px"
  status-pill-success:
    backgroundColor: "{colors.settled-wash}"
    textColor: "{colors.settled-green}"
    rounded: "{rounded.pill}"
    padding: "0 7px"
    height: "20px"
  status-pill-unknown:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.breach-red}"
    rounded: "{rounded.pill}"
    padding: "0 7px"
    height: "20px"
  panel:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "14px"
  tab-active:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "0"
    padding: "8px 0 7px"
    height: "30px"
  nav-item-active:
    backgroundColor: "{colors.selection-wash}"
    textColor: "{colors.pressed-cobalt}"
    rounded: "{rounded.md}"
    padding: "7px 2px"
    width: "44px"
  table-header:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.quiet-text}"
    typography: "{typography.label}"
    height: "32px"
  workflow-node:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "7px 9px 6px 11px"
    width: "120px"
    height: "72px"
---

# Design System: 交易工作台

## Overview

**Creative North Star: "The Operable Ledger / 可操作的交易台账"**

交易工作台首先是一本正在运行的台账，然后才是一个界面。四区运行台把工作流图、节点参数与结果、待确认计划和证据放在同一屏内；每一块表面都对应一个可命名的交易对象——工作流、修订、轮次、节点结果、意图、批次、计划、原单、成交、核对证据。版式借用账本的组织方式：列对齐、细规则线、标签与值成对、状态像盖章一样落在对象旁边，而不是另起一块总览仪表盘。

视觉采用品类标准（canon），不建立世界观。浅中性灰作桌面，白面板承载内容，1px 规则线完成分组，6px 圆角保持工具感；蓝色是唯一的操作强调色，只落在当前要执行的下一步。信息密度接近 TradingView 的数据面板：表格行高 38px，表头吸顶，数字右对齐并使用表格数字；紧凑但不拥挤，靠对齐和留白建立秩序，而不是靠卡片与阴影。

被明确拒绝的做法：渐变、玻璃、装饰插画、英雄式大数字卡片、把「未知」画成红色的错误、用颜色单独表达状态、以及在本地库为空时暗示账户为空或委托已被受理。界面必须让「不知道」和「失败」都保有独立的、可读的表达。

**Key Characteristics:**
- 桌面 1280–1600 的四区运行台：顶栏、图标导航、工作流列表、画布、检查器、证据坞。
- 冷灰桌面 #f4f5f7、白面板、1px 规则线、6px 圆角；静态表面不投影。
- 每个视图只有一个蓝底填充主操作，其余为描边、幽灵或文字按钮。
- 12px 密集表格、38px 行高、吸顶表头；所有数量、金额和比例使用表格数字。
- 状态胶囊始终带文字；未知使用虚线描边，错误与未知不合并。
- 画布节点、运行线节点与结果行共享同一次选中高亮，形成跨面板定位。
- 阴影只属于弹窗、抽屉和拖拽中的浮层。

## Colors

冷灰纸面配单一操作蓝，语义色只负责状态与节点分类，不承担装饰。

### Primary

- **Operable Blue**（`#2563eb`）：当前视图唯一的主操作，例如「触发轮次」「保存定义」「确认计划」；也是选中描边、焦点环和链接色。
- **Pressed Cobalt**（`#1d4ed8`）：主操作悬停与按下，导航激活态文字；比主蓝更深，避免悬停时变亮而失去层级。
- **Selection Wash**（`#eff4ff`）：选中行、激活导航项和当前公式行的底色；与蓝色描边一起表达「正在看这个」。
- **On Primary**（`#ffffff`）：蓝底按钮文字；不使用带透明度的白色。

### Secondary — Status

- **Settled Green**（`#067647`）落在 **Settled Wash**（`#ecfdf3`）上：成功、可用、已完成、已保存。
- **Attention Amber**（`#b54708`）落在 **Attention Wash**（`#fffaeb`）上：待确认、受限、需要人工处理。
- **Breach Red**（`#b42318`）落在 **Breach Wash**（`#fef3f2`）上：失败、阻断、已撤销或危险操作。
- **Info Blue**（`#175cd3`）落在 **Info Wash**（`#eff8ff`）上：中性提示、来源与终端信息；与主操作蓝区分用途。
- **Unknown Outline**（`#fda29b`）：只用于「结果未知」的虚线边框和节点问题边框，不填充成实心红。

### Tertiary — Node Kinds

- **Positions Violet**（`#7f56d9`）：持仓节点。
- **Set Teal**（`#0e9384`）：集合运算节点。
- **Filter Orange**（`#dc6803`）：过滤节点。
- **Sort Violet**（`#6941c6`）：排序节点。
- **Take Slate**（`#475467`）：截取节点。
- 来源、买入、卖出节点分别复用 Info Blue、Settled Green、Breach Red；颜色只做节点类型的辅助识别，节点标题始终可读。

### Neutral

- **Desk Gray**（`#f4f5f7`）：应用桌面和页面底色；所有内容面板浮在它上面。
- **Panel White**（`#ffffff`）：面板、表格、检查器、弹窗和输入框表面。
- **Recessed Gray**（`#f9fafb`）：表头按钮、悬停行、页脚和次级区域；比白面板低一层，不使用阴影制造凹陷。
- **Ink**（`#1f2937`）：正文、值、节点名称和主要标题。
- **Ink Secondary**（`#344054`）：按钮文字、时间、次级标签。
- **Quiet Text**（`#667085`）：表头、字段提示、占位符和元数据；在白底上保持可读。
- **Quiet Text Strong**（`#5f6b7a`）：页面说明与门禁说明；用于需要比 Quiet Text 更实的次级文字。
- **Rule Gray**（`#e4e7ec`）：面板、表头和主要分隔线。
- **Rule Strong**（`#d0d5dd`）：输入框、按钮和节点卡边框；比规则线更明确地表示可操作边界。

### Named Rules

**The One Primary Rule.** 每个视图只允许一个蓝底填充主操作。蓝色越少，下一步越清楚；其余动作一律描边、幽灵或文字。

**The State-Not-Color Rule.** 状态必须同时有文字；未知使用虚线描边和「未知」字样，不能只靠红、黄、绿区分，也不能把未知并入失败。

## Typography

**Display Font:** Microsoft YaHei UI（fallback: Microsoft YaHei, system-ui, sans-serif）
**Body Font:** Microsoft YaHei UI（fallback: Microsoft YaHei, system-ui, sans-serif）
**Label/Mono Font:** Bahnschrift（数字）；Cascadia Mono（公式与 ID）

**Character:** 中文界面字保持中性、窄行距和高信息密度；数字交给 Bahnschrift 形成账本列，公式与标识符交给 Cascadia Mono。三套字分工明确，不混排、不装饰。

### Hierarchy

- **Display**（600，20px，1.3，-0.02em）：仅用于分区页标题，例如「公式」「交易单元」「执行」；一屏只有一个。
- **Headline**（600，16px，1.3）：产品名和极少数的模块级标题；不与页面标题争夺层级。
- **Title**（600，13px，1.4）：面板标题、检查器标题、配置区标题；与正文同字号，用字重和位置区分。
- **Body**（400，13px，1.45）：界面正文、字段和说明；页面说明最大 74ch，避免长行。
- **Table**（400，12px，1.4）：表格单元格、列表行和节点结果；承载主要数据密度。
- **Label**（600，10px，1.2，0.04em）：表头、节点类型、状态元数据和分组标签；不使用全大写英文转换。
- **Numeric**（500，12px，1.2，`tnum`）：数量、价格、金额、比例与时间；列内右对齐，等宽数字防止跳动。
- **Code**（400，12px，1.55）：公式文本、参数表达式、证券与对象 ID；允许横向滚动，不强制换行。

### Named Rules

**The Tabular Money Rule.** 所有数量、金额、价格和比例使用 Bahnschrift 与 `tnum`；数值列右对齐，单位写在表头或字段提示中，不在每个单元格重复。

## Layout

应用壳是两行网格：56px 顶栏加下方工作区；工作区再由 56px 图标导航和主内容组成。运行台是一个固定四区 deck：236px 工作流列表、弹性画布、332px 检查器，底部 300px 证据坞横跨画布与检查器。分区页使用 20px 上、24px 左右的页面内边距，面板间距 16px；面板内部 14px，表头 12px/14px。整个应用最小宽度 1280px，低于 1280px 时显示桌面窗口提示，不把运行台重排成移动端。

断点按信息让位顺序工作：≤1439px 工作流列表收到 220px、检查器收到 300px，产品副标题隐藏；≤1359px 检查器变成 360px 固定抽屉，deck 改为「列表 + 主区 / 列表 + 证据坞」两列，顶栏只隐藏日期与星期，六个服务信号及其状态文字保留；≤1199px 分区页的双栏和三栏布局收为单栏，公式库改为静态列表，状态摘要变为三列；≤1100px 证据坞右侧摘要隐藏，只保留主表。桌面上限按 1600px 设计，更宽时面板继续伸展，但说明文字保持 74ch 上限。

画布是空间主角：节点 120×72px，按正交折线连接，箭头 6×6px；画布网格点提供定位，不提供装饰。证据坞与画布之间用一条规则线分隔，选中节点时运行线卡片和结果行同时高亮，用户不需要在面板间重新寻找对象。

### Named Rules

**The Evidence-Adjacent Rule.** 计划、原单、成交与核对证据必须同屏相邻；确认动作不离开被确认对象超过一个面板，追溯不被路由打断。

## Elevation & Depth

系统默认平铺。深度由底色层级和 1px 规则线表达：Desk Gray 是最低层，Panel White 是内容层，Recessed Gray 是内容层里的凹陷区域；不使用投影模拟卡片浮起。唯一的常规投影是画布节点在静止时的 1px 环境阴影，用来把 120×72px 的小卡从点阵网格上分离出来。弹窗、抽屉和拖拽浮层使用统一的重投影，明确表示它们暂时离开文档流。

### Shadow Vocabulary

- **Node Rest**（`box-shadow: 0 1px 2px rgba(16, 24, 40, 0.05)`）：仅画布节点；让节点边界在网格上可读。
- **Overlay**（`box-shadow: 0 12px 32px rgba(16, 24, 40, 0.16), 0 2px 6px rgba(16, 24, 40, 0.08)`）：弹窗、检查器抽屉和拖拽中的浮层。
- **Focus Halo**（`box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.12)`）：输入框聚焦时的外环；与 1px 主蓝边框同时出现。

### Named Rules

**The Flat-Except-Overlay Rule.** 静态表面只用底色层级和 1px 规则线；阴影只给真正离开文档流的浮层，以及画布节点那 1px 的静止分离。

## Shapes

形状语言是工具化的：控件、面板、节点统一 6px 圆角（`--radius`），弹窗和门禁大容器用 8px（`--radius-lg`），状态胶囊用 999px。没有切角、没有超大圆角、没有胶囊形按钮。分隔靠 1px 直线；当前标签用 2px 蓝色下划线；节点类型用 5px 圆点，连接端口用 10px 空心圆；连线是水平/垂直段组成的正交折线，终点是 6×6px 实心箭头。

### Named Rules

**The Six-Pixel Rule.** 控件、面板和节点一律 6px 圆角；8px 只留给弹窗与门禁容器，999px 只给状态胶囊。圆角不随尺寸增大而膨胀。

## Components

### Buttons

- **Shape:** 6px 圆角，30px 高；小号 26px 高、11px 字。
- **Primary:** 蓝底白字，1px 同色边框；每个视图只有一个，例如「触发轮次」。悬停转为 Pressed Cobalt。
- **Secondary:** 白底、Rule Strong 边框、Ink Secondary 文字；悬停转 Recessed Gray 并把边框加深到 `#98a2b3`。
- **Ghost / Link:** 透明底；幽灵按钮悬停得到浅灰底，文字按钮只加下划线。危险操作使用白底红字加浅红边框，不用实心红按钮。
- **Focus:** 全局 `:focus-visible` 为 2px 主蓝外框、1px 偏移；不使用发光。

### Chips / Pills

- **Style:** 20px 高、999px 圆角、10.5px/500 文字；成功、警告、危险、信息各自使用浅色底、同色系 1px 边框和深色文字。
- **Unknown:** 白底、1px 虚线 `#fda29b` 边框、红字；与实心浅红的失败胶囊明确区分。
- **State:** 胶囊只表达状态，不作为筛选按钮；可点击的筛选使用标签页或描边按钮，避免把展示与操作混成一种控件。

### Panels / Containers

- **Corner Style:** 6px。
- **Background:** Panel White；页脚和表头局部使用 Recessed Gray。
- **Border:** 1px Rule Gray；运行台内相邻面板共用一条边，不重复描边。
- **Shadow Strategy:** 无；见 Elevation & Depth。
- **Internal Padding:** 头部 12px/14px，主体 14px；表格面板使用 flush 主体，让表头贴边并吸顶。

### Inputs / Fields

- **Style:** 30px 高、6px 圆角、1px Rule Strong 边框、白底、12px 文字；文本域使用 Cascadia Mono、12px/1.55，最小高度 120px。
- **Focus:** 边框转主蓝，同时出现 3px `rgba(37, 99, 235, 0.12)` 外环；不使用浏览器默认轮廓。
- **Error / Disabled:** 错误通过红色说明文字和 Notice 表达，不只改边框颜色；禁用态使用 Recessed Gray 底和 Quiet Text 文字，保持可读。

### Navigation

- **Style:** 56px 宽图标导航，20px 线性图标、10px 中文标签、7px/2px 内边距；默认 Quiet Text，悬停浅灰底，激活为 Selection Wash 底加 Pressed Cobalt 文字。
- **Topbar:** 56px 高，白底、1px 下边框；左侧产品名、北京时间和时段，右侧六个服务信号（7px 状态点加 10px 状态文字）、刷新与设置。窗口变窄时先让日期和星期退出，不隐藏服务状态文字。
- **Mobile:** 不提供移动导航；低于 1280px 由桌面门禁接管。

### Tabs

- **Style:** 11.5px 文字，16px 间距，底部 1px 规则线；默认 Quiet Text，悬停转 Ink，激活转 Ink 并加 2px 主蓝下划线。
- **Counts:** 计数使用 9px Bahnschrift 胶囊，底色 `#f2f4f7`；标签与计数之间留 5px，不把计数做成独立按钮。

### Data Tables

- **Style:** 12px 正文，38px 行高，32px 吸顶表头；表头 10px/600/0.04em、Quiet Text，底部 1px 规则线；行间使用 `#f0f2f5` 细线。
- **States:** 悬停行 Recessed Gray，选中行 Selection Wash；选中行不额外加左侧色条，避免与节点选中描边争夺注意力。
- **Numbers:** 数字列右对齐并使用 Bahnschrift 表格数字；空值用「—」，不用 0 代替未知。

### Workflow Node (Signature)

- **Shape:** 120×72px、6px 圆角、1px Rule Strong 边框、白底、静止时 1px 环境阴影。
- **Content:** 顶部 9px 节点类型加 5px 类型色点，中部 12px/600 节点名，底部 9px 指标标签加 12px Bahnschrift 数值；连接端口为 10px 空心圆。
- **States:** 悬停边框加深；选中为主蓝边框加 2px 主蓝外框；有问题时边框转 `#fda29b`，但类型点与标题仍可读。选中同时点亮运行线卡片和结果行，这是全系统的「选中即定位」签名。

### Inspector Footer

- **Rule:** 画布工具条是修订保存的唯一入口；检查器只提供「撤销改动」和「保存修订在画布工具条」提示，不重复放保存按钮。
- **Reason:** 同一动作出现两次会让用户怀疑哪一次真正生效；唯一入口也让主操作「触发轮次」保持唯一填充。

## Do's and Don'ts

### Do:

- **Do** 把蓝色填充留给每个视图当前唯一的主操作，其余动作使用描边、幽灵或文字按钮。
- **Do** 所有数量、金额、价格和比例使用 Bahnschrift 与 `tnum`，数值列右对齐，单位写在表头或字段提示。
- **Do** 每个状态同时给文字和形状线索；未知使用虚线描边，失败使用实心浅红底，两者不合并。
- **Do** 让计划、原单、成交与证据同屏相邻；确认和追溯不离开当前对象。
- **Do** 使用 1px 规则线和底色层级分组，保持 6px 圆角、30px 控件和 38px 表格行的桌面密度。
- **Do** 用统一选中高亮把画布节点、运行线卡片和结果行连起来，让用户始终知道「正在看哪一个」。
- **Do** 保留空状态和门禁说明的具体原因，例如「空库不代表空账户 · 新图默认暂停」。

### Don't:

- **Don't** 使用渐变、玻璃、装饰插画、世界观隐喻或英雄式大数字卡片。
- **Don't** 用颜色单独表达状态，或把「结果未知」画成与「失败」相同的实心红色。
- **Don't** 在同一视图放第二个蓝底填充按钮；保存与触发不能同时争夺主操作。
- **Don't** 在静态面板上使用投影，或在卡片里再套圆角卡片；深度只用底色和规则线。
- **Don't** 把图标按钮做成无标签、无 tooltip、无 `aria-label` 的孤岛。
- **Don't** 在 1280px 以下把运行台重排成移动端；显示桌面窗口要求，保留完整操作能力。
- **Don't** 用 0 代替未知数量，或在本地库为空时暗示账户为空、计划已受理。
