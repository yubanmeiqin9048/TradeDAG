---
version: 1
slug: "web-src-app-tsx"
primary_target: "web/src/App.tsx"
related_targets: ["web/src/index.css","web/src/components/shell.tsx","web/src/components/quick-switcher.tsx","web/src/components/quick-peek.tsx","web/src/components/workflow-dock.tsx","web/src/components/pnl-chart.tsx","web/src/pages/overview.tsx","web/src/pages/pending.tsx","web/src/pages/execution.tsx","web/src/pages/fills.tsx","web/src/pages/workflows.tsx","web/src/pages/formulas.tsx","web/src/pages/units.tsx","web/src/pages/plugins.tsx"]
---

# Surface Brief: TradeDAG（全站工作台）

- **Scope & Mode:** Full local web workbench (`web/src/App.tsx` and all workspaces: 总览、盘中执行、委托与成交、工作流、公式库、账户账本、设置) · `operate` mode.
- **Audience & Job:** Single A-share individual operator on Windows widescreen (1920px+ and half-screen alongside broker terminal) reviewing trading performance and attribution, executing call-auction/intraday fixed-plan confirmations and exception checks, reconciling orders/fills and simulation cycles, and authoring workflows/formulas before the open.
- **User-Oriented IA:** Grouped flat 6+1 navigation under **执行** (总览 default home, 盘中执行, 委托与成交), **策略** (工作流, 公式库) and **资产** (账户账本), plus pinned footer **设置** (plugins, terminal session, fee rules, backups); legacy hash routes preserved (`#/system`, `#/units/fee-rule`, `#/plugins/fee-rule`, `#/overview`).
- **Constraints:** A-share buy red / sell sky blue, with profit red and loss green strictly reserved for P&L semantics (zero green outside losses; ok/done states use Linear indigo filled-circle checkmarks); honest `commit_unknown` / missing / missing-quote states never disguised as 0 or success; live vs simulated always distinguished by text plus dot; strict Decimal string formatting with tabular numerals; 100% offline local loopback (self-hosted WOFF2 fonts, self-drawn SVG charts bundled in `web/static`, zero external requests); light mode primary with equal-craft dark mode parity.

## Direction contract

- **THESIS:** An achromatic, inset-canvas clearing desk where quiet structural elevation separates workspaces and A-share buy red, sell sky blue, profit/loss P&L, and amber unknown alerts carry the chromatic signal while Linear indigo unifies primary controls and completed checkmarks; refuses nested bordered cards, boxed admin chrome, backend-resource tab sprawl, and colored side stripes.
- **OWN-WORLD:** Swiss Clearing Sheet — platinum rail `#efeff0` cradling a low-glare soft-snow canvas `#f9f9fa` (`#ffffff` cards; deep-indigo rail `#13131c` / twilight-blue canvas `#191a23` / uplight indigo cards `#21222c` in dark), hairline borders, restrained `surface`/`control` shadows, self-hosted Geist + JetBrains Mono tabular numerals, and a single Linear indigo accent (`#5e6ad2`) reserved for primary actions, switches, checkboxes, focus rings, ok/done checkmarks, live dots and live-order markers.
- **STORY:** On arrival the operator reads account performance at a glance (net P&L, win rate, profit factor, drawdown, equity curve, attribution) and jumps by pulse pills to pending plans, open orders, running workflows, or anomalies; confirming or cancelling a fixed plan happens in place, then pivots smoothly to the strategy studio or account ledger without losing filter scope.
- **FIRST VIEWPORT:** Left `220px` collapsible rail (`56px` icon rail on narrow screens) grouped 执行 / 策略 / 资产 + bottom settings and tri-state theme switch; right elevated `14px`-radius canvas with a single `52px` header (workspace title, grouped inline segmented tabs, session badge, `Ctrl+K` quick switcher, `SystemPulse` capsule, Beijing clock). Overview shows environment/range filters with four pulse pills, a five-column KPI card, an 8/4 grid of cumulative/daily P&L SVG chart and risk breakdown, and detail tabs for buy tracking, closed trades, and unit/security attribution.
- **FORM:** Swiss Clearing Sheet (`model-pick`, position 1 of 7 grounded candidates, `code-led` matching `.impeccable/mocks/decision/model-pick.html`), `seed:8656b1bcca2baa4c`; evolved in code through the 6+1 workbench structure, overview analytics, simulation panels, quick-peek drawer, and command palette.
- **FINISH:** unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, `.impeccable/design.json`, and every shipping raster carrying its provenance.
