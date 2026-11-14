# 轻量交易系统

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

规格 #17 已确定 FastAPI、SQLite、SQLAlchemy、Alembic，以及 React、TypeScript、Vite、shadcn/ui 和 Tailwind CSS；构建后由核心托管，运行时无需 Node。

## Users

个人单账户 A 股用户，在自己的计算机上配置选股来源和股池，检查任务及交易能力。

## Product Purpose

把外部候选经可解释筛选和交易约束后交给单个交易终端；委托和成交依据可靠证据分别表达。

## Operating Context

仅监听 127.0.0.1，桌面优先、中文、浅色工具型管理界面。Windows 完整适配须实机验收；Linux 保证非终端模块可启动。

## Capabilities and Constraints

#18 提供运行总览和系统状态两页、配置与能力说明、任务接收和进度查询。自动买入和卖出在首次及每次重启后关闭。未验收来源、市场和终端阻止交易。后续页面由后续工单实施。

## Evidence on Hand

事实来源为 GitHub #17 和 #18 规格。不存在已在线验收或已实盘交易证据，页面不可虚构运行指标、持仓或成交。

## Product Principles

- 明确展示可用、缺失和未验收能力。
- 任务接收不代表交易受理或成交。
- 错误给出中文原因及恢复方向。
- 凭据不回传页面，业务配置只从数据库读取。
