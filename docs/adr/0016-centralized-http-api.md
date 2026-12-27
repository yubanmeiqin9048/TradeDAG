---
status: accepted
---

# 按业务职责集中工作台 HTTP 接口

> **v3 演进说明**：本文所述单向 HTTP 隔离边界在 v3 中继续保持；对应实现路径已从原顶层 `api/`、`contracts/` 迁入 `src/tradedag/http/`（路由组位于 `src/tradedag/http/routes/`、应用装配位于 `src/tradedag/http/app.py`、OpenAPI 导出位于 `src/tradedag/http/openapi.py`）与 `src/tradedag/kernel/`，详见 [ADR-0036](0036-v3-modular-architecture.md)。

路由跟随业务模块存放便于就近修改，但接口分散，存储和业务代码也曾为了复用模型而依赖管理接口。工作台 HTTP 路由统一放在 `api/`，按业务职责分文件，新路由组在 `api/application.py` 显式注册，运行时与 OpenAPI 导出使用同一份路由表。

请求解析、HTTP 专用模型、错误映射和 SSE 编码归 `api/`。跨层复用的命令与视图归 `contracts/`，业务规则和事务仍由原服务负责。宿主入口负责装配，业务、存储和共享契约不反向导入 HTTP 层。插件使用的 Python 契约仍由 [ADR-0012](0012-generic-plugin-framework.md) 规定，不随 HTTP 接口迁移。
