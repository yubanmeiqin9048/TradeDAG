---
version: 1
slug: "web-src-app-tsx"
primary_target: "web/src/App.tsx"
related_targets: ["web/src/index.css","web/src/components/shell.tsx","web/src/pages/pending.tsx","web/src/pages/workflows.tsx","web/src/pages/formulas.tsx","web/src/pages/units.tsx","web/src/pages/execution.tsx","web/src/pages/plugins.tsx"]
---

# Surface Brief: TradeDAG（全站重塑）

- **Scope & Mode:** Full web workbench (`web/src/App.tsx` and all workspaces) · `operate` mode.
- **Audience & Job:** Single A-share individual operator on Windows widescreen (1920px+ and half-screen alongside broker terminal) executing call-auction/intraday plan confirmations, intraday exception checks, post-close reconciliation, and pre-market workflow/formula authoring.
- **User-Oriented IA:** Converge 6 backend-resource modules into 3 core task workspaces (**盘中执行**, **策略编排**, **账户账本**) + pinned footer **设置** (plugins, terminal session, fee rules, backups), preserving backward-compatible hash routes.
- **Constraints:** A-share buy red / sell green; honest `commit_unknown` / missing states never disguised as 0 or success; strict Decimal string formatting with tabular numerals; 100% offline local loopback (self-hosted WOFF2 fonts bundled in `web/static`, zero external requests); daytime light mode primary with equal-craft dark mode parity.

## Direction contract

- **THESIS:** Replace the dated blue-gray boxed admin dashboard with an achromatic, inset-canvas clearing desk where quiet structural elevation separates workspaces and A-share buy red, sell green, and amber unknown alerts carry 100% of the chromatic signal; refuses nested bordered cards and backend-resource tab sprawl.
- **OWN-WORLD:** Swiss Clearing Sheet — `#f4f4f5` outer shell cradling a gently rounded (`12px`) pure-white `#ffffff` inset canvas (`#09090b` / `#18181b` in dark), `#18181b` obsidian primary controls (`#fafafa` in dark), razor-thin translucent borders, subtle `shadow-2xs`/`shadow-xs` tactile elevation on controls and ticket panels, self-hosted crisp sans + JetBrains Mono tabular numerals, zero decorative cobalt chrome.
- **STORY:** On arrival, the operator immediately sees pending plans ranked by deadline, any `commit_unknown` order requiring terminal verification, active entry authorization summary, and available cash — confirming or canceling fixed plans with zero page-hopping, then pivoting smoothly to strategy studio or account ledger.
- **FIRST VIEWPORT:** Left `224px` collapsible rail (`#f4f4f5`) with 3 task workspaces + bottom settings and theme toggle; right elevated pure-white inset canvas (`12px` radius) with a single `52px` header (workspace title, trading session chip, live/entry pulse, Beijing clock), split cleanly into a frameless high-density action queue (left) with compact summary/filter bar and a ticket-style execution detail card (right, `430px`) holding stock identity, countdown, fixed decimal specs, identity chain, and sticky obsidian confirmation footer.
- **FORM:** Swiss Clearing Sheet (`model-pick`, position 1 of 7 grounded candidates, `code-led` matching `.impeccable/mocks/decision/model-pick.html`), `seed:8656b1bcca2baa4c`.
- **FINISH:** unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance.
