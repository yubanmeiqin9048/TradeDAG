# 通达信公式解释引擎与兼容边界调查

研究日期：2026-11-20。对应 [通达信公式解释引擎与兼容边界调查](https://github.com/yubanmeiqin9048/trading/issues/103)，背景为[单行情源、公式因子与工作流工作台重构决策地图](https://github.com/yubanmeiqin9048/trading/issues/101)。本报告服务于后续人机决策，**没有选定引擎，也没有承诺函数白名单**。

## 范围与证据口径

- **文档事实**：来自通达信官方文档或维护者声明；声明不等于兼容性验收。
- **源码事实**：读取固定 commit，引用具体文件与行号；不把 README 的“完整兼容”当作结论。
- **实测**：仅下文列明的 Windows 合成输入实验。
- **推论／建议**：本报告对接入代价和契约的判断，须后续讨论。
- **尚未知**：缺少安装、客户端对照或负载验证，不能写成通过。

本仓库基线为 `5562fbef280433ac2ed6ef2ca8fe8f050bc8134a`，Python 要求为 `>=3.12`，现依赖固定 `eltdx==3.3.5`。新版本空数据起步、eltdx 单行情来源、明确公式兼容子集和删除本地 Python 扩展入口已经获得用户确认；执行模型仍待重新讨论。[项目声明](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/pyproject.toml#L5-L23)、[单行情源、公式因子与工作流工作台重构决策地图](https://github.com/yubanmeiqin9048/trading/issues/101)

只深入两个现有 Python 解析器，再与最小自建解释器比较。未安装候选库，未运行上游真实行情示例，未调用真实行情或交易，未读取凭据；只新增本报告。已读取工作树 AGENTS.md、GLOSSARY.md、docs/agents/domain.md 和 docs/agents/issue-tracker.md。

## 可供决策的结论

1. **现有实现能提供解析器骨架，不能直接承担本项目的通达信兼容承诺。** DTrader 确有 lexer → AST → interpreter 和可复用编译接口，但常见注释、累计窗口、动态周期与缺值语义存在具体缺口；Elohia 确有 AST 解释器，但缺少 `:` 输出语法、中文标识符及一致的序列广播。证据见下面两个路线及实验。
2. **公式语法与行情契约必须分别确定。** 官方 `VOL` 为手，当前仓库行情合同为股；官方 `CLOSE` 随客户端复权状态变化，当前适配器明确请求不复权。即使函数计算式相同，也会得到不同结果。[官方函数表](https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html)、[仓库单位](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/contracts/market.py#L75-L87)、[eltdx 适配器](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/market/adapters/eltdx.py#L178-L221)
3. **主要自担工作不是补几个函数名，而是制定可验证的语言和数值契约。** 输入时点、未完成 K 线、参数、预热、缺值、输出选择和未来数据约束，都不能交给库的默认行为。建议后续以“经改造的现有解析器”与“自行实现小语法和受控函数注册表”为主要讨论方向；这是研究建议，不是用户选择。

## 路线一：DTrader-store/formula-python

固定源码：[`3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a`](https://github.com/DTrader-store/formula-python/tree/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a)。

| 项目 | 已核实情况与接入含义 |
| --- | --- |
| 真实解析能力 | 有独立 lexer、递归下降 parser、dataclass AST、解释执行；支持 `:=`、`:`、分号、算术比较、AND/OR、中文名称、单引号文本及双引号外部引用字面量。[parser](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/parser.py#L27-L225)、[lexer](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/lexer.py#L33-L110) |
| 语法缺口 | lexer 无注释分支，`{说明}` 实测报错。双引号引用只查执行变量，并不加载另一指标／证券／周期的数据。官方示例确实使用花括号注释和跨周期引用。[lexer 操作符](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/lexer.py#L112-L168)、[引用求值](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/interpreter.py#L91-L110)、[官方中级示例](https://help.tdx.com.cn/gspt/docs/markdown/redword/redbook9.html)、[官方高级示例](https://help.tdx.com.cn/gspt/docs/markdown/redword/redbook10.html) |
| 参数与动态输入 | `N:=2` 可作为常量周期；公开 facade 只接收公式和 `list[MarketData]`，无参数 schema 或独立参数映射。`MarketData` 只有 OHLCV/amount，无证券、时间、报价时间戳；注册表无 DYNAINFO。要支持外部参数和即时行情，需要宿主适配。[engine](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/engine.py#L13-L29)、[输入结构](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/types.py#L9-L18)、[函数注册表](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L1028-L1113) |
| 输出 | 有 `:` 时只返回显式输出及绘图事件；没有 `:` 时会把 `:=` 的中间序列也作为输出。标量放在 result.variables，序列放在 result.outputs；调用方不能直接假定“最后一项就是选股条件”。[结果构建](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/interpreter.py#L164-L187) |
| Windows/Python | 元数据声明 Python `>=3.9`，核心无第三方运行依赖；AkShare/pandas 仅为 examples extra。本次在 Windows 11、CPython 3.14.10 跑通部分合成案例；**没有验证安装打包、Python 3.12 或所有后续 Python 版本**。[pyproject](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/pyproject.toml#L1-L24) |
| 维护／许可 | GitHub API 读取的最新 commit 日期为 2026-05-06，未归档，无 GitHub release；不能由此推断今后的维护承诺。元数据写 MIT，但该 commit 的源码树没有独立 LICENSE 文件，API 亦未识别许可证；在复制／再分发前应补核完整授权和应保留文本，不能只拿 classifier 作验收。[commit](https://github.com/DTrader-store/formula-python/commit/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a)、[版本库](https://github.com/DTrader-store/formula-python)、[许可声明](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/pyproject.toml#L10-L18) |
| 批量特点 | compile 与 execute 分离，可对多只股票复用 AST；每次 execute 新建解释器，没有多证券批量／增量接口。MA 为线性滚动循环，HHV/LLV 切片取极值、COUNT 重扫窗口，按源码推断相应计算约为 O(T×N)；不能借用其 Go 同源项目的增量能力或性能宣传。[engine](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/engine.py#L16-L29)、[函数实现](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L244-L439) |

**研究判断**：适合评估“保留解析骨架、重定数值与宿主合同”的路线。它节省语法基础工作，仍需补注释、参数与数据适配、缺值处理和因果函数约束；不是即插即用引擎。

## 路线二：Elohia/pytdx-formula-interpreter

固定源码：[`8c4bf3903755ae921405f612976b0b2a8792f1f3`](https://github.com/Elohia/pytdx-formula-interpreter/tree/8c4bf3903755ae921405f612976b0b2a8792f1f3)。此路线只做源码审查，**未运行或安装**。

| 项目 | 已核实情况与接入含义 |
| --- | --- |
| 解析／输出 | 有 lexer、parser、AST visitor，不只是 Python 指标包装。但 lexer 的标识符仅 `[A-Za-z_][A-Za-z0-9_]*`，字符串只识别双引号；token 与 parser 支持 `:=`，没有单独 `:` 输出声明。程序只返回最后一条语句的值，不提供通达信多输出语义。[lexer](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/lexer/lexer.py#L42-L59)、[token](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/lexer/tokens.py#L190-L226)、[parser](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/parser/parser.py#L85-L136)、[返回值](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/core/evaluator.py#L52-L66) |
| 注释／参数／输入 | 支持 `{…}`、`//`、`#` 注释。context 接收 DataFrame/dict；内置行情名只有 OPEN/HIGH/LOW/CLOSE/VOLUME/AMOUNT，C/VOL 等别名须另处理。context 可设变量，但 evaluate 的 `**kwargs` 没有绑定参数的实现；没有 DYNAINFO 数据适配。[注释](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/lexer/lexer.py#L42-L59)、[context](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/core/context.py#L25-L79)、[变量读取](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/core/context.py#L108-L148)、[evaluate](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/core/interpreter.py#L36-L81)、[函数清单](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/builtin_functions.py#L191-L218) |
| 数值风险 | evaluator 把标量和序列双方都转成 `pd.Series` 再做运算，由此推断 `CLOSE*100` 等可能发生索引对齐而非标量广播，需先复现并修复。多次 evaluate 复用同一 context，局部变量隔离也须自行确定。[运算](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/core/evaluator.py#L277-L354)、[解释器上下文](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/core/interpreter.py#L28-L75) |
| Windows/Python／依赖 | setup 声明 `>=3.8`、OS Independent、Alpha，列出的 Python classifier 到 3.11；这不等于证明 3.12 不支持，也不等于已经验过 3.12。setup 读取 requirements 全部非注释条目作为 install_requires，因而标成“可选”的 numba、开发、文档和调试依赖也会进入安装依赖。未验证其 Windows wheels 或依赖解析。[setup](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/setup.py#L1-L49)、[requirements](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/requirements.txt) |
| 维护／许可／批量 | 最新 commit 日期为 2025-09-04，未归档；有同日的 `tdx` release。LICENSE 明确为 CC BY-NC 4.0，带署名及非商业限制；不能据“个人交易”自行认定授权适用，需要明确许可判断或另获授权。pandas 函数有序列计算，但部分时序函数仍循环；未发现跨证券批量契约，未测吞吐。[commit](https://github.com/Elohia/pytdx-formula-interpreter/commit/8c4bf3903755ae921405f612976b0b2a8792f1f3)、[release](https://github.com/Elohia/pytdx-formula-interpreter/releases/tag/tdx)、[LICENSE](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/LICENSE)、[许可发布方说明](https://creativecommons.org/licenses/by-nc/4.0/)、[时序函数](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/temporal.py#L85-L109) |

**研究判断**：展示了 pandas 数值后端与 AST 分离的路线，但当前语法、广播、依赖及许可门槛较多，不宜只根据“完整语法／52 个函数”的宣传直接纳入产品。

MyTT 作为边界对照，不另列第三条引擎路线：其示例是先把行情放进 Python 变量，再执行 `MA5=MA(CLOSE,5)`，核心文件提供 numpy/pandas 指标函数；它不接收 `MA5:MA(CLOSE,5);` 这样的公式文本并完成解析。若采用它，仍需自建 parser／AST、限制函数与处理缺值，不能通过 eval/exec 用户文本省略这些工作。[维护者用法](https://github.com/mpquant/MyTT/blob/7cd36ae13cae56657284badc8d5a6b7b8ed62a37/README.md#L26-L64)、[核心函数](https://github.com/mpquant/MyTT/blob/7cd36ae13cae56657284badc8d5a6b7b8ed62a37/MyTT.py#L19-L95)

## 常用函数：同名不等于同语义

官方基准为[函数表](https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html)与[公式初级说明](https://help.tdx.com.cn/gspt/docs/markdown/redword/level1.html)。官方文字给出 EMA/SMA 递推式、COUNT 的 `N<=0` 累计口径、HHV/LLV 的 `N=0` 累计口径，并说明 MA/EMA 支持变量周期；高级文档有 `MA(C,E2)` 的序列周期示例。该公开资料不足以给所有函数补齐首值、内部缺值恢复和浮点容差真值表，不能自行填成“官方行为”。[官方高级示例](https://help.tdx.com.cn/gspt/docs/markdown/redword/redbook10.html)

| 函数／语义 | DTrader 源码／实测 | Elohia 源码事实 | 对后续决策的影响 |
| --- | --- | --- | --- |
| REF | 常量非负位移；越界补 NaN，拒绝序列位移 | `Series.shift(periods)`，periods 参数为整数 | 变量位移、越界平滑与 REFV 差别须明确 |
| MA | 完整 N 个值才有效；N 大于总长度直接报错；拒绝序列 N | `rolling(N,min_periods=1).mean()` | 新股／短历史的结果不同；固定参数与动态周期是两种能力 |
| EMA | 首项直接作种子，再按 `2/(N+1)` 递推；前导 NaN 会污染全部后续值 | `ewm(span=N,adjust=False).mean()` | 不同历史起点、缺值恢复可能造成结果分歧，不能只规定“取 N 根” |
| SMA | 三参数按 `(M*X+(N-M)*Y前值)/N`；二参数竟转为 MA | `ewm(alpha=M/N,adjust=False)`，权重有默认值 | 通达信 SMA 不能误当普通简单均线；是否允许省略参数须裁决 |
| CROSS | 两个序列，当前 `A>B` 且前项 `A<=B`；不广播标量 | Series 当前比较与 shift(1) 比较 | 首根、相等、缺值、常数阈值均需案例 |
| COUNT | 完整窗口，拒绝 N=0；函数内 NaN 不计数 | 布尔转 int 后 rolling，min_periods=1，参数 min_value=1 | 均不具备官方累计窗口原样语义；缺失不能自动当不满足 |
| HHV／LLV | 完整窗口，拒绝 N=0；逐窗口取极值 | rolling/min_periods=1，参数 min_value=1 | 首窗口和累计模式都须处理；内部 NaN 还需专门验证 |

上表源码定位：[DTrader 周期校验](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L164-L172)、[MA/EMA](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L244-L275)、[REF 至 COUNT](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L328-L439)；[Elohia MA/EMA/SMA](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/technical.py#L39-L139)、[REF](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/temporal.py#L40-L57)、[CROSS](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/temporal.py#L219-L240)、[COUNT/HHV/LLV](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/mathematical.py#L205-L305)。

## Windows 最小离线实验

**实测环境**：Windows 11，CPython 3.14.10，64 位；使用项目虚拟环境解释器加 `-I -B -S`。先用 gh 只读取得固定 commit 的十个 `formula_python/*.py` 源码，再通过 stdin 和自定义 importlib 内存加载器导入；不安装包、不写候选源码／pyc、不导入 examples。Python 求值阶段审计钩子拒绝 `socket.*` 与 `subprocess.*`。加载器的 compile/exec 只执行已审阅的上游模块，**公式文本仍由上游 AST 解释器处理**，不是任意用户 Python 执行入口。

首轮 harness 在打印 `platform.platform()` 时触发了被禁止的主机名 socket 审计，退出于公式实验之前；移除这项环境展示后重跑成功。该失败不作为引擎结果。最终运行退出码 0，注册表计数 85，逐条运行 23 个合成公式，包含预期错误；没有声称全部公式通过。

输入从旧到新，`C=[1,2,3,2,4]`；每根 `open=C, high=C+1, low=C-1, volume=100, amount=10000`。以下 NaN 为报告展示记号；原始浮点值为 NaN。

| 公式／调用 | 实际结果 |
| --- | --- |
| `N:=2; X:MA(C,N);` | X=`[NaN,1.5,2.5,2.5,3]` |
| `A:=MA(C,2); X:C>A;` | 只返回 X=`[0,1,1,0,1]`；第一项缺失的 MA 比较被变成普通 0 |
| `A:=MA(C,2); B:=EMA(C,2);` | 无 `:` 时 A、B 都作为序列输出 |
| `{comment} X:C;` | LexerError，首个 `{` 不支持 |
| `X:MA(C,IF(C>2,2,3));` | 运行错误：周期必须是 number，拒绝序列 |
| `X:MA(C,10);` | 运行错误：周期须在 1 至 5 之间 |
| `X:REF(C,1);` | `[NaN,1,2,3,2]` |
| `X:HHV(C,0);`、`X:COUNT(C>0,0);` | 都报周期错误 |
| `X:HHV(C,2);`、`X:LLV(C,2);` | 分别为 `[NaN,2,3,3,4]`、`[NaN,1,2,2,2]` |
| `X:COUNT(C>0,2);` | `[NaN,2,2,2,2]` |
| `X:CROSS(C,2);` | 运行错误：必须都是数组 |
| `X:SMA(C,3,1);` | `[1,1.333333,1.888889,1.925926,2.617284]`，表中缩短显示小数 |
| `X:SMA(C,3);` | `[NaN,NaN,2,2.333333,3]`，实际走了 MA |
| `X:REFX(C,1);` | `[2,3,2,4,NaN]`，默认可访问未来输入 |
| `X:DYNAINFO(7);`、`X:DRAWNULL;` | 分别为函数未定义、变量未定义 |
| `X:DRAWNULL() AND 1;`、`X:IF(DRAWNULL(),1,0);` | 都返回标量 1，缺值被当成真 |
| `X:IF(C>0,1,1/0);` | 报除零错误，未选择分支也先求值 |
| `X:EMA(REF(C,1),2);` | 全部 NaN |
| `X:MA(REF(C,1),2);` | `[NaN,NaN,1.5,2.5,2.5]`，窗口移出缺值后可恢复 |

可复核的最小核心调用如下；复验需使用上述固定源码，不能换成浮动最新版后仍沿用本表结论：

```python
from formula_python import FormulaEngine, MarketData

bars = [MarketData(c, c, c + 1, c - 1, 100, 10000) for c in [1, 2, 3, 2, 4]]
result = FormulaEngine().run("N:=2; X:MA(C,N);", bars)
print([(output.name, output.data) for output in result.outputs])
```

实测只证明指定源码在本机解释器下的这些行为，未与通达信客户端逐点对照，未证明完整 Windows/Python 3.12 支持，更未测全市场性能。缺值问题另可从源码复核：比较返回 0/1、逻辑用 `!=0`、IF 两分支先求值，而 COUNT 使用另一套排除 NaN 的 truthy 规则，内部并不一致。[运算与参数求值](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/interpreter.py#L108-L153)、[truthy](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L102-L107)、[IF](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L361-L372)

## 两条现有路线都不能代定的数据边界

**动态输入与时点（文档事实 → 推论）**：官方 DYNAINFO(4) 在开盘前返回 0，DYNAINFO(7) 在没有现价时可返回昨收，DYNAINFO(14) 为比率、显示百分比要乘 100；这些是通达信语义，并不是本项目自动补价的授权。两个候选都没有现成的 DYNAINFO 行情适配。若纳入动态函数，需按函数编号定义 eltdx 字段、单位、取样时间与有效性，明确“复现官方替代值”还是“本项目缺失不可计算”，不能悄悄把即时标量铺到历史当作当日可知序列。[官方函数表](https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html)、[单行情源、公式因子与工作流工作台重构决策地图](https://github.com/yubanmeiqin9048/trading/issues/101)

**复权、数量与 K 线状态（源码事实 → 待决）**：当前适配器将 eltdx 的手乘 100 后交付股，且只接受不复权日线；官方公式的 VOL 为手，CLOSE 可能为复权价格。因此公式适配层要决定是否转回手、采用何种复权以及是否纳入今天尚未收盘的 K 线。现有 FactorInputs 的历史截至昨日只是旧合同，不能因复用它而默认决定新买卖条件的时点。[当前换算](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/market/adapters/eltdx.py#L186-L221)、[旧因子输入](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/contracts/factors.py#L49-L61)、[官方价格与单位](https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html)

**缺失与预热（建议）**：需要区分输入缺失、历史不足、非法参数、数值无效、正常 false。建议保留“不可计算不等于未满足条件”的领域含义，决定是否用有效性掩码和原因随数值传播，而非让 NaN 比较直接成为淘汰。EMA/SMA 还要选种子、预热长度／误差标准、断档后重启或恢复方式；本票未替用户决定。[现有术语合同](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/contracts/factors.py#L27-L35)、[当前有限值结果](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/contracts/factors.py#L64-L80)

**未来函数（文档／源码事实 → 建议）**：官方明确标记 REFX/REFXV、BACKSET、BARSNEXT、XMA、ZIG、PEAK/TROUGH 等为未来函数。DTrader 默认注册 REFX/REFXV，Elohia 有 BACKSET；均不能默认作为实时条件执行。CONST 取整段最后值、跨周期对齐以及即时／最新财务事实用于历史也可能改变历史输出，即使函数名没有“未来”标注。建议后续分别裁决允许能力、带来源时点的数据输入、编译期检查与前缀不变性测试，不能仅搜索几个危险函数名。[官方函数表](https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html)、[DTrader 注册](https://github.com/DTrader-store/formula-python/blob/3e4c871b2e9bb5fe9e160f5cc986286c53fcb36a/formula_python/functions.py#L1054-L1057)、[Elohia BACKSET](https://github.com/Elohia/pytdx-formula-interpreter/blob/8c4bf3903755ae921405f612976b0b2a8792f1f3/tdx_interpreter/functions/temporal.py#L345-L391)。前缀不变性的建议口径是：对已完成周期，在相同输入口径下追加后续数据不改变之前的输出；不能把今天当前 K 线更新与改写过去混为一谈。

## 最小自建解释器与路线比较

**设计建议，未实现、未测算工期**：仅为最终确认的文本子集写 tokenizer、表达式 parser 和 AST；逐节点求值，受控函数注册表声明参数、窗口、因果性及输入需求。用户只传公式文本、参数和受控数据；不开放 import、属性访问、任意 Python 回调或 eval/exec。使用 Python 实现解释器并不保留本地 Python 扩展入口；当前应替换的入口恰是读取用户 `.py` 后 exec 的 loader。[旧扩展入口](https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/factors/loader.py#L22-L46)、[通达信公式解释引擎与兼容边界调查](https://github.com/yubanmeiqin9048/trading/issues/103)

| 路线 | 可复用部分 | 必须自行承担 | 进入后续验证的前提 |
| --- | --- | --- | --- |
| 改造 DTrader Python | lexer/parser/AST、编译接口、基础函数实现 | 注释、参数／行情适配、输出约束、缺值和未来能力控制，补齐所选函数语义 | 核实许可文本，接受维护分支或封装／修补成本 |
| 改造 Elohia | AST visitor、部分 pandas 函数与函数元数据 | 输出／中文／字符串语法、广播、依赖瘦身、数据契约、缺值和因果限制 | 先解决授权适用问题，再评估大幅修补是否仍划算 |
| 最小自建 | 可参考官方公开语义与本次验收样例；不默认复制第三方代码 | 解析器、类型／序列规则、函数、错误定位、测试与长期维护全部自担 | 先确定小而明确的公式样本和函数范围，接受不支持项被明确拒绝 |

自建可先采用标准库序列或经裁决的数值依赖；选择数组后端不等于增加用户脚本能力。建议编译一次、按证券执行，记录引擎／语言版本、公式摘要、参数快照、数据时点与复权口径。正式吞吐目标应等市场范围、节点与调度裁决后再设定；本报告没有全市场扫描秒数或增量正确性承诺。[单行情源、公式因子与工作流工作台重构决策地图](https://github.com/yubanmeiqin9048/trading/issues/101)

## 交给后续 HITL 的最少问题与验收入口

1. **先看实际公式样本**：首批文本是单输出选股、多输出指标的某个指定输出，还是两者均需？参数是否只允许显式标量，是否需要随周期变化的 N？文字公式导入与加密／二进制公式文件导入不能视为同一能力；后者本次未调查。
2. **确定数据与缺值合同**：日线／其他周期、复权、VOL 单位、停牌缺口、今日 K 线、动态报价取样与有效期；false 与不可计算如何分别交给筛选节点和买卖条件。不能由此提前决定交易发送、预算或持仓模型。
3. **再选引擎与能力集合**：对许可、修补成本和自维护成本取舍，确定可接受的兼容差异及版本化规则；尚未选择任何函数清单。

裁决后建议验收使用固定人工序列，覆盖 `:=`／`:`／注释／参数、REF 越界、N=0、短历史、EMA/SMA 首值与内部断点、CROSS 相等与首根、标量广播、除零和缺失传播；用同一输入与已知客户端版本做离线对照。对已完成 K 线追加未来数据检查历史输出稳定性，并对同一当前 K 线重复更新检查不重复累加。再用确定的证券数、历史长度、公式数量测时间与内存。以上是后续验收建议，均未被本次实验代替。

**尚未知／限制**：没有通达信客户端逐值基准；未验证两个候选的发行包安装、依赖锁定或 Windows/Python 3.12 CI；未复现 Elohia 广播问题；未核定 DTrader 完整许可文本及 Elohia 非商业条款对目标用途的适用性；eltdx 动态字段覆盖、复权和时间戳的完整映射由行情研究及后续决策补齐；未测全市场吞吐、并发隔离、增量执行或资源上限。研究范围已收敛，不继续横向收集更多指标库。

## 本次交付验证

- gh 只读取得上述研究票、决策地图及固定上游源码、仓库元数据和 release 列表；网络事实同时核对维护者源码与通达信／许可发布方网页。
- 完成 DTrader 的 23 项合成输入观察，成功／错误均如实列出；未运行 Elohia、MyTT 或真实数据示例。
- 本次仅文档变更，检查 Markdown 结构、引用与报告内源码行号，并运行 `git diff --check`；按 AGENTS.md 不运行产品 ruff／ty／pytest／Web 检查。
- 仅提交这一份 Markdown 到 `research/tdx-formula-engine`，不开 PR、不合并；issue resolution、关闭和地图摘要由主代理处理。
