# 轻量交易系统

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

规格 #38 及目录、迁移决议 #36/#37 确定根职责包、标准库共享合同与单一核心入口。管理使用 FastAPI，存储使用 SQLite/SQLAlchemy 和新格式显式迁移；Web 使用 React、TypeScript、Vite、shadcn/ui 和 Tailwind CSS，构建后同源托管，运行时无需 Node。#17 未被改写的业务规则继续有效。

## Users

个人单账户 A 股用户，在自己的计算机上配置选股来源和股池，检查任务及交易能力。

## Product Purpose

把外部候选经可解释筛选和交易约束后交给单个交易终端；委托和成交依据可靠证据分别表达。

## Operating Context

仅监听 127.0.0.1，桌面优先、中文、浅色工具型管理界面。Windows 完整适配须实机验收；Linux 保证非终端模块可启动。

## Capabilities and Constraints

当前提供运行总览、股池、持仓、委托与成交、系统状态五个入口，覆盖候选和因子解释、预算与归属、任务进度、人工核对和自动化设置。行情由 eltdx 主供、BaoStock 补充，开盘因子与排序使用统一指标。自动买入和卖出在首次、重启及恢复后关闭。未验收来源、市场和终端阻止相关交易。

## Evidence on Hand

事实来源为 GitHub #38 及其引用决议、#17 保留业务合同，离线验证正文见 [#38 归档索引](https://github.com/yubanmeiqin9048/trading/issues/38#issuecomment-6907825974)及对应工单评论。离线替身与安装验证不构成在线来源、实盘、Windows 终端或便携包现场验收证据，页面只展示可靠记录。

## Product Principles

- 明确展示可用、缺失和未验收能力。
- 任务接收不代表交易受理或成交。
- 错误给出中文原因及恢复方向。
- 凭据不回传页面，业务配置只从数据库读取。
