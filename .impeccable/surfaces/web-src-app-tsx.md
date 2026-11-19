---
version: 1
slug: "web-src-app-tsx"
primary_target: "web/src/App.tsx"
related_targets: []
---

# / 今日指标单

- 范围：本机交易管理全站（/、/pools、/factors、/screen、/holdings、/orders、/status、/settings）。
- 模式：Operate（桌面优先、浅色、单账户）。
- 用户与任务：北京开盘前或盘中，快速判断哪些候选可操作、哪些被阻断、缺什么证据，再核对股池、因子预设与委托。
- 约束：使用真实接口数据；中文；键盘可达；状态不能只靠颜色；不虚构交易能力；因子预设是管理模板，应用时写入股池配置。

## Direction contract

THESIS: 把选股与执行呈现为一份可核对的指标单：每个数值都有参考区间、观测时刻与复查项；拒绝把数据堆成通用仪表盘。
OWN-WORLD: 白色报告面板落在冷薄荷灰纸面；墨黑正文、参考蓝、正常薄荷带、异常红与缺测琥珀；系统中文无衬线加 Spline Sans Mono 数据字；1px 规则线与表格字段，无阴影、无圆角装饰。签名件是参考区间轨道：阈值刻度、正常带与实测值同轴。
STORY: 先读今日结论与异常数，再沿股池列表进入指标单，核对逐因子结果与证据；缺测与阻断必须显式，不被绿色掩盖。
FIRST VIEWPORT: 顶部 58px 导航；标题「今日指标单」与一句结论；四格报告摘要；下方三栏：238px 股池列表、1fr 逐因子指标单、352px 单股指标单与复查项。主操作是「开始本轮筛选」。
FORM: 体检报告/指标单，第一手有序名单第 1 位（IMPECCABLE'S PICK）；seed: seed:4f216e16f2b70e62。用户在重新发牌后明确改选：「选上一轮的体检报告吧」。
FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance.

未决：自定义因子的短标签（后端只给长名称，前端先用映射与回退）。移动端导航已改为换行，宽表在自身范围内滚动或收起次要列。
