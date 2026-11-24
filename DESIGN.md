# 本机交易工作台 · 界面设计约定

风格为「行业标准面板」（canon-r2），提供浅色与深色两套主题。按 PRODUCT.md，不参考任何既有界面；演示数据须标明为合成，不得虚构券商受理、连通或授权状态。

## 主题

- 侧栏底部「外观」三段按钮：浅色 / 深色 / 系统。默认跟随系统（`prefers-color-scheme`），系统变化时实时切换；无法探测时回退深色。
- 偏好存于 `localStorage` 的 `workbench.theme`（`light` / `dark`，跟随系统时不存），多个标签页同步。
- 深色由 `<html class="dark">` 启用，同时设置 `color-scheme`。`web/public/theme-init.js` 在首屏前同步应用，避免闪烁；后端 CSP 禁止内联脚本，所以不能内联。规则与 `web/src/lib/theme.ts` 保持一致。
- 组件只用语义令牌，不写死十六进制颜色、`white/` `black/` 叠加或 Tailwind 调色板色号。悬停与表头的淡叠加用 `bg-overlay/[.02]`～`/5`（浅色为深色叠加，深色为白色叠加）。

## 令牌（web/src/index.css）

值按「浅色 / 深色」列出。

| 用途 | 令牌 | 值 |
| --- | --- | --- |
| 页面 / 侧栏 / 卡片 / 内嵌区 | `--background` `--sidebar` `--card` `--inset` | #f3f5f8 / #e9edf2 / #ffffff / #f6f8fa；#161b24 / #11151c / #1e2430 / #191e28 |
| 正文 / 次要 / 弱化 | `--foreground` `--body` `--muted-foreground` `--faint` | #111827 / #374151 / #556070 / #6b7485；#eef1f5 / #d6dbe3 / #a7b0bf / #8a94a6 |
| 边框 / 弱边框 / 输入框 | `--border` `--border-soft` `--input` | #d6dce5 / #e5e9ef / #c3cbd7；#323b4c / #2a3241 / #414c61 |
| 主操作与选中 | `--primary` `--ring` | #2563eb；#3b82f6 |
| 买入 / 卖出 | `--buy` `--sell` | #dc2626 / #16a34a；#ef4444 / #22c55e（A 股红涨绿跌） |
| 状态底色 | `--ok` `--warn` `--destructive` `--info` | #16a34a / #d97706 / #dc2626 / #2563eb；#22c55e / #f59e0b / #dc2626 / #60a5fa |
| 状态文字 | `--ok-fg` `--warn-fg` `--fail-fg` | #15803d / #b45309 / #b91c1c；#4ade80 / #fbbf24 / #fca5a5 |
| 公式高亮 | `--syntax-function` `--syntax-field` `--syntax-parameter` | 浅色取深色调，深色取亮色调 |

字体：正文 Inter + 微软雅黑；标识、代码、金额、时刻用等宽字体（JetBrains Mono / Cascadia Mono）。圆角 9px。

## 布局

- 外壳：左侧导航（待处理、工作流、公式库、交易单元、执行与核对、系统），顶栏显示交易时段、各服务状态和北京时间。
- 列表加详情：左栏列表（选中项用左侧 2px 主色内阴影），右栏详情卡片。
- 卡片头 `CardHeader`：标题、单行说明、右侧附注。说明会截断，所以要短；完整解释放在卡片正文里。

## 状态与文案

- 徽标有五种色调：`live` 进行中、`ok` 成功或可用、`warn` 受限或需注意、`fail` 失败、`mute` 中性或未知。
- 按钮不能点时，原因直接写在卡片里，不只放在悬停提示中。
- 只读内容显示成纯文本，不用禁用状态的输入框（透明度 45% 时看不清）。
- 空状态要说明下一步做什么，比如「尚无交易单元 · 创建单元」。
- 时间一律按北京时间显示；列表注明「读取于 HH:MM:SS」。

## 命令与错误

- 每次写操作带 `Idempotency-Key`。后端明确拒绝（4xx）后换新键；结果未知（`commit_unknown`、网络中断、5xx）时沿用原键，并提示「按原身份重试」。
- 错误统一按后端 `Problem` 显示（`code` + `message`，可能带 `node_id`、`edge_id`、`field` 定位）。框架层的 400/404/405 也返回 Problem。
- 不可逆或对外的操作（归档、授权提交）先弹确认。

## 图编辑器

- 深链 `#/workflows/{id}/edit`，以当前修订为底稿；保存时带 `expected_revision_id`，遇到 `revision_conflict` 不覆盖，提示重新载入。
- 坐标按 8px 对齐，只用于展示，不决定执行次序。
- 从节点右侧端口拖线连接；起点节点没有入口，交易节点没有出口。点选节点或连线，按 Delete 删除。
- 本地校验（`web/src/lib/graph.ts`）和 `scheduler/graph.py` 的规则一致，但一次列出全部问题；有问题的节点和连线描红，问题清单点一下就能定位。
- 连线默认用 `--muted-foreground`，选中用主色，有问题用 `--destructive`。
