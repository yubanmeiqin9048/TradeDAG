---
name: 轻量交易系统
description: "桌面优先的本机交易管理界面：用指标单核对条件、实测值与证据。"
colors:
  ground: "#f3f6f4"
  panel: "#ffffff"
  ink: "#17201d"
  muted: "#5f6b66"
  rule: "#d8dfdb"
  hair: "#e9efec"
  reference-blue: "#2c5d7c"
  reference-blue-hover: "#234b64"
  normal-band: "#dde9e3"
  row-selected: "#eef4f1"
  row-hover: "#f7faf8"
  abnormal: "#b23a2c"
  missing: "#9a6a1c"
  passed: "#2f6b4f"
  warning-surface: "#fdf7e9"
  warning-text: "#6d4c0f"
  error-surface: "#fdf1ef"
  error-text: "#85291e"
typography:
  display:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "26px"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.02em"
  headline:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "18px"
    fontWeight: 600
  title:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "13px"
    fontWeight: 600
  body:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "14px"
    lineHeight: 1.55
  body-dense:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "12px"
    fontWeight: 400
  body-secondary:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "11px"
  label:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "10px"
  table-label:
    fontFamily: '"Spline Sans Mono", "Cascadia Mono", ui-monospace, SFMono-Regular, monospace'
    fontSize: "9px"
    fontWeight: 500
    letterSpacing: "0.1em"
  control:
    fontFamily: 'system-ui, "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
    fontSize: "12px"
    fontWeight: 500
spacing:
  label-gap: "4px"
  control-gap: "8px"
  field-inset: "10px"
  cell-inset: "12px"
  report-gap: "14px"
  sheet-inset: "16px"
  page-gutter: "20px"
  page-gutter-wide: "24px"
components:
  button-primary:
    backgroundColor: "{colors.reference-blue}"
    textColor: "{colors.panel}"
    typography: "{typography.control}"
    height: "34px"
    padding: "0 13px"
  button-primary-hover:
    backgroundColor: "{colors.reference-blue-hover}"
  button-secondary:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    height: "34px"
    padding: "0 13px"
  button-quiet:
    backgroundColor: "transparent"
    textColor: "{colors.reference-blue}"
    typography: "{typography.control}"
    height: "34px"
    padding: "0 8px"
  button-danger:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.abnormal}"
    typography: "{typography.control}"
    height: "34px"
    padding: "0 13px"
  input:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    typography: "{typography.body-dense}"
    height: "34px"
    padding: "0 10px"
  report-sheet:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
  sheet-heading:
    typography: "{typography.title}"
    padding: "0 14px"
  navigation:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.muted}"
  data-table:
    width: "100%"
  data-table-header:
    typography: "{typography.table-label}"
    textColor: "{colors.muted}"
    height: "30px"
    padding: "0 12px"
  data-table-row:
    typography: "{typography.body-dense}"
    height: "38px"
    padding: "0 12px"
  data-table-row-selected:
    backgroundColor: "{colors.row-selected}"
  pool-row-selected:
    backgroundColor: "{colors.row-selected}"
  status-pass:
    textColor: "{colors.passed}"
  status-fail:
    textColor: "{colors.abnormal}"
  status-missing:
    textColor: "{colors.missing}"
  status-idle:
    textColor: "{colors.muted}"
  reference-track:
    height: "22px"
  notice-info:
    backgroundColor: "{colors.panel}"
    padding: "10px 12px"
  notice-warning:
    backgroundColor: "{colors.warning-surface}"
    textColor: "{colors.warning-text}"
  notice-error:
    backgroundColor: "{colors.error-surface}"
    textColor: "{colors.error-text}"
---

# Design System: 轻量交易系统

## Overview

**Creative North Star: "可核对的指标单"**

像一张严谨、安静的工作报告：白色报告纸落在冷薄荷灰底上，信息靠标题、表头和细线组织，不靠装饰争夺注意力。界面使用中文，操作直接写明动作，必要的后果和恢复方向保留文字。

先让结论与异常好找，再让条件、实测值和证据能逐项核对。有可解析阈值的测量项，在同一条轨道上对照参考带、刻度和实测值；没有数据就写明缺测，不画成成功。

**Key Characteristics:**
- 白纸、细线、直角；选中也不抬高表面。
- 密集但可对读的表格，数据用等宽字和等宽数字。
- 缺测与阻断有明确文字；参考区间轨道是辨识度最高的组件。

## Colors

冷薄荷灰与墨黑构成报告底色；蓝用于交互与读图参照，绿、红、琥珀不作装饰色。

### Primary

- **参考蓝** (`#2c5d7c`)：主操作、链接、选中线和键盘焦点，也是参考带边线和常态实测标记的颜色。主按钮悬停用更深的蓝（`#234b64`）。

### Secondary

- **参考带薄荷** (`#dde9e3`)：只填出符合条件的范围，不给整行数据着色。选中行有独立的淡薄荷底（`#eef4f1`）。
- **通过绿** (`#2f6b4f`)：用于通过、有效或完成等明确状态的文字和实心方块。

### Tertiary

- **异常红** (`#b23a2c`)：用于淘汰、失败、阻断、风险操作及阈值刻度；错误提示使用更深的红字（`#85291e`）和浅红底（`#fdf1ef`）。阈值刻度本身并不判定异常。
- **缺测琥珀** (`#9a6a1c`)：用于缺测、待复查以及需要核对的状态；警告提示用深琥珀文字（`#6d4c0f`）和浅琥珀底（`#fdf7e9`）。小号琥珀状态字在白纸上使用，不把低对比的浅薄荷底组合当作默认。

### Neutral

- **冷薄荷灰纸面** (`#f3f6f4`) 与 **白色报告纸** (`#ffffff`)：用底色区别页面与可核对的内容区。
- **墨黑** (`#17201d`) 与 **次要墨灰** (`#5f6b66`)：正文、标题和主值用墨黑；字段标签、时间及辅助说明用墨灰。
- **结构线** (`#d8dfdb`) 定义面板、表头和控件；**内部分隔线** (`#e9efec`) 隔开同组行。可点击行悬停用近白底（`#f7faf8`）。

### Named Rules

**The Status Has a Shape Rule.** 状态标记必须同时包含业务文字和轮廓；颜色仅辅助辨认。红色阈值刻度是参照，不能替代状态判断。

## Typography

中文正文与操作标签使用系统无衬线。数据栈列出 Spline Sans Mono，构建未自托管该字体，实际可落到 Cascadia Mono 或系统等宽字。页面标题沿用报告式尺寸和字重，不把当前平台字形固化为专用展示字体。

### Hierarchy

- **页面标题**（26px、600、1.25、−0.02em）：直写页面名称；必要结论放在下方，不在标题上方另加眉题。
- **主体名称 / 表单节标题**（18px、600 / 13px、600）：前者定位所选对象，后者给报告分节。摘要数值是独立的等宽数据（20px），不承担页面标题职责。
- **正文 / 密集正文**（14px、1.55 / 12px、400）：前者为页面基准，后者用于表格和输入；次要提示与状态多为 11px。
- **标签 / 表头**（10px / 9px、500、0.1em）：用于字段名及表头。等宽批次、时间、参数等元数据可用 9–10px，追踪字距随角色调整；这不是缩小关键证据的理由。

### Named Rules

**The Monospace Is Data Rule.** 等宽字属于代码、金额、指标、日期、参数和表格标注；用等宽数字和右对齐帮助比较，不用它装饰标题。

**The Evidence Stays Together Rule.** 当一处并列显示来源与观测时间时，从同一因子证据记录取值。汇总视图可以分别列出来源和时间，但不能暗示它们逐一对应。

## Layout

页头、正文和页脚共用居中的最大宽度（1480px），常规横向留白（20px），宽屏从 1024px 起（24px）。页头用竖向内距（上下各 10px）围住导航项（36px 高），底部收 1px 结构线，允许换行，不锁定整条页头高度。

报告工作区用 14px 间距分开固定宽度边栏和弹性主表。桌面已实现三列报告（238px / 弹性 / 352px）、股池双栏（280px / 弹性）和审计双栏（弹性 / 380px）。1180px 及以下，三列降为 220px / 弹性且末块跨列，审计改为单列；760px 及以下报告和股池均堆叠，普通数据表在自身范围内横向滚动。表头、表行分别以 30px、38px 为常态，字段和常规按钮为 34px；不阻止需要换行的内容增高。

768px 以下导航移到品牌下方并换行。640px 以下，因子汇总隐藏「未运行」「最近来源」，保留的五列可换行；逐股审计隐藏「名称」「评分」「最后依据」，保留序、代码、因子计数和状态。窄屏优先让异常、状态和进入详情的路径留在视野内。

## Elevation & Depth

白纸与冷灰底形成层次，1px 外框和分隔线交代边界，没有投影层级。选中列表或表行用淡薄荷底和 1px 内嵌蓝线；全局键盘焦点用 2px 蓝色外轮廓并偏移 2px。输入聚焦用蓝色边框和紧贴外侧的 1px 蓝环。它们是状态线，不是阴影。

### Named Rules

**The Flat Sheet Rule.** 用纸面、细线和行距分组；不要用投影、悬浮位移或多层卡片表示层级。

## Shapes

面板和控件是直角；轮廓常为 1px，不使用圆角标记胶囊或彩色装饰边条。状态用约 6px 的实心方块（通过）、空心方块（淘汰或阻断）、旋转方块（缺测或待核对）及短横（中性等待）。参考区间的实测标记是上尖三角（9 × 13px），与状态符号独立。

## Components

### Buttons

动作名称优先，线描 SVG 只辅助识别。常规按钮高 34px，左右内距 13px。主按钮为蓝底白字，悬停加深；次级按钮为白底墨字与细框；安静按钮是透明底蓝字，左右内距 8px，悬停给淡薄荷底；危险按钮用白底、红字与红框。键盘使用全局焦点线，禁用状态降至半透明并停止悬停反馈。

### Inputs / Fields

左上是文字标签，字段占满列宽：白底、1px 结构线、34px 高、左右 10px。聚焦用蓝边和紧贴外沿的 1px 蓝环，`aria-invalid` 对应红边。多行输入延续同一轮廓，可垂直缩放。

### Cards / Containers

报告面板不是装饰卡片：白底、直角和 1px 结构线。面板标题栏最小高 40px，左右内距 14px，下方用线与正文区分；右侧可放批次、代码或计数。表格可紧接标题栏；简单说明用内距（常见 16px），无需为字段另套一张卡。

### Navigation

白底顶栏包含产品名、辅助标识和带线描图标的中文入口。未选用墨灰，悬停显现细线和墨黑字；当前页用 `aria-current="page"`、稍重墨字与 2px 参考蓝下划线。页内筛选 tabs 用同样的下划线语法，以 `aria-selected` 表达选项。窄屏换行而非裁断入口。

### Data Table and Pool Row

表头用低调的等宽标签，分数和计数等可比较数值用等宽数字并靠右。行内状态保留文字，股票代码可作为键盘可达的详情链接。选中行用淡薄荷填色与蓝色内嵌上下线，外侧收边；股池行用同色填充和完整内嵌外框。可点击行悬停用近白底，不凭阴影区分。

### Status Mark and Notice

紧凑的状态标记始终带文字，不做胶囊标签；用方块、空心方块、菱形、短横区分四组形态。提示是有细边的整面板：信息用白色，警告与错误用浅琥珀与浅红；配线描图标、明确的状态或原因，错误提示可带重试操作。

### Reference Range Track

有可解析数值阈值就画轨道，将灰基线、带蓝边的薄荷参考区间、红色阈值刻度与实测三角放在同一轴上。单侧条件只画一个阈值；区间条件画两个。实测默认蓝色，淘汰时红色；无有效实测时只画琥珀双虚线并写明「缺测」，不画三角或零值。无法解析阈值时保留条件文字或显示「无参考区间」；仅用于排序的值不伪装成筛选判断。实测数字、单位、条件与状态仍以文字呈现，轨道不是唯一信息源。

轨道唯一的专门动效是实测三角位置变化（260ms，`cubic-bezier(0.16, 1, 0.3, 1)`），在减少动态效果偏好下关闭。普通悬停和焦点只做状态反馈，不加入场景入场动画。

## Do's and Don'ts

### Do:

- **Do** 用白纸、冷灰底和 1px 细线建立结构；用内嵌蓝线标示选中。
- **Do** 把条件、实测值、单位和状态排在一起；能画参考区间时让刻度与实测共轴。
- **Do** 在窄屏保留状态、异常和进入详情的入口；让宽表在自身范围内滚动。

### Don't:

- **Don't** 把缺测填零、画成通过，或把来自不同因子记录的来源和时间拼成一条证据。
- **Don't** 用圆角卡片栅格、装饰渐变、投影、彩色侧边条或标题前的眉题取代报告层级。
- **Don't** 仅用颜色传递状态，或为普通内容加入分散的入场动画。
