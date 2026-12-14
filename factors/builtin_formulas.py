"""
工作台初始化时写入公式库的内置通达信公式。
基础筛选、行情技术、形态信号与持仓条件均在公式文本中表达，阈值和输出组合由工作流选用。
"""

from contracts.formulas import Definition, Output, Parameter


def _period(name: str, default: int) -> Parameter:
    return Parameter(name, "integer", default, 1, 10000)


def _formula(
    formula_id: str,
    name: str,
    text: str,
    numbers: tuple[str, ...] = (),
    signals: tuple[str, ...] = (),
    parameters: tuple[Parameter, ...] = (),
) -> Definition:
    return Definition(
        formula_id,
        name,
        text,
        parameters,
        tuple(Output(name, "number") for name in numbers) + tuple(Output(name, "signal") for name in signals),
    )


LIMIT_STATUS = _formula(
    "builtin-limit-status",
    "行情技术 · 涨停状态",
    "{收盘状态取最近已收盘交易日，盘中为上一交易日。开盘和当前状态使用当日涨停价。}\n"
    "收盘涨停:收盘封板;\n收盘未涨停:收盘封板=0;\n"
    "开盘涨停:DYNAINFO(4)=DYNAINFO(26);\n开盘未涨停:DYNAINFO(4)<DYNAINFO(26);\n"
    "当前涨停:DYNAINFO(7)=DYNAINFO(26);\n当前未涨停:DYNAINFO(7)<DYNAINFO(26);",
    signals=("收盘涨停", "收盘未涨停", "开盘涨停", "开盘未涨停", "当前涨停", "当前未涨停"),
)


BUILTIN_FORMULAS = (
    LIMIT_STATUS,
    _formula(
        "builtin-dragon-board",
        "行情指标 · 近期龙虎榜",
        "{按已收盘日线统计，同日多次上榜只计一次。}\n上榜次数:COUNT(上榜,DAYS);",
        numbers=("上榜次数",),
        parameters=(Parameter("DAYS", "integer", 10, 1, 60),),
    ),
    _formula(
        "builtin-position-drawdown",
        "持仓条件 · 自买入高点回撤",
        "{包含最早剩余批次的买入日，按不复权价格计算百分数。}\n回撤率:(1-DYNAINFO(7)/买入以来最高价)*100;",
        ("回撤率",),
    ),
    _formula(
        "builtin-seal", "行情技术 · 封单额", "{最近已收盘交易日封单额，单位元。}\n封单额:收盘封单额;", ("封单额",)
    ),
    _formula(
        "builtin-seal-ratio",
        "行情技术 · 封成比",
        "{最近已收盘交易日封单额除以同日成交额；任一事实缺失时不可计算。}\n封成比:收盘封单额/AMOUNT;",
        ("封成比",),
    ),
    _formula(
        "builtin-limit-up-events",
        "行情技术 · 涨停与炸板事件",
        "{涨停和开板统计最近 DAYS 个已收盘交易日；连板使用输入窗口，无法确定起点时不可计算。}\n"
        "涨停次数:COUNT(收盘封板,DAYS);\n连板数:BARSLASTCOUNT(收盘封板);\n炸板次数:SUM(开板次数,DAYS);",
        ("涨停次数", "连板数", "炸板次数"),
        parameters=(_period("DAYS", 5),),
    ),
    _formula(
        "builtin-open-auction",
        "行情技术 · 开盘集合竞价",
        "{使用 9:25 最终撮合值；金额单位元。}\n价格:竞价最终价;\n金额:竞价成交额;\n涨幅:(竞价最终价/DYNAINFO(3)-1)*100;",
        ("价格", "金额", "涨幅"),
    ),
    _formula(
        "builtin-main-net-inflow",
        "行情技术 · 主力净流入",
        "{当日动态数据，金额单位元。}\n净流入:当日主力净流入;",
        ("净流入",),
    ),
    _formula(
        "builtin-listing-age",
        "基础筛选 · 上市年龄",
        "{按自然日计算，上市当日为 0；上市日期未知时不可计算。}\n天数:上市自然日数;",
        ("天数",),
    ),
    _formula(
        "builtin-exclude-board",
        "基础筛选 · 板块排除",
        "{仅用于项目标的范围内的沪深 A 股；参数 1 排除、0 保留，末尾条件为真时保留。}\n"
        "主板:=CODELIKE('60') OR CODELIKE('00');\n创业板:=CODELIKE('30');\n科创板:=CODELIKE('688');\n"
        "NOT((主板 AND MAIN=1) OR (创业板 AND GEM=1) OR (科创板 AND STAR=1));",
        parameters=tuple(Parameter(n, "integer", d, 0, 1) for n, d in (("MAIN", 0), ("GEM", 0), ("STAR", 1))),
    ),
    _formula(
        "builtin-industry",
        "基础筛选 · 行业匹配",
        "{复制后将云服务改为行情来源提供的行业全名。}\nINBLOCK('HY.云服务');",
    ),
    _formula(
        "builtin-exclude-st",
        "基础筛选 · 排除 ST 与退市",
        "{按证券名称筛选，末尾条件为真时保留。}\n"
        "NOT(NAMELIKE('ST') OR NAMELIKE('*ST') OR NAMELIKE('SST') OR NAMELIKE('S*ST') OR NAMEINCLUDE('退'));",
    ),
    _formula(
        "builtin-range",
        "基础筛选 · 字段区间",
        "{工作流设置所选输出的上下限。价格元，涨幅百分数，市值亿元；股本取当前值。}\n"
        "现价:DYNAINFO(7);\n涨幅:DYNAINFO(14)*100;\n开盘涨幅:(DYNAINFO(4)/DYNAINFO(3)-1)*100;\n"
        "总市值:DYNAINFO(7)*TOTALCAPITAL*100/100000000;\n流通市值:DYNAINFO(7)*CAPITAL*100/100000000;",
        ("现价", "涨幅", "开盘涨幅", "总市值", "流通市值"),
    ),
    _formula(
        "builtin-not-limit-up",
        "基础筛选 · 未涨停",
        "{距涨停按昨收计算百分点；「允许」要求距离严格大于 BUFFER，等于 BUFFER 时不通过。"
        "当日涨停价未知时不可计算。}\n"
        "距涨停:(DYNAINFO(26)-DYNAINFO(7))/DYNAINFO(3)*100;\n"
        "允许:DYNAINFO(7)<DYNAINFO(26)-DYNAINFO(3)*BUFFER/100;",
        ("距涨停",),
        ("允许",),
        (Parameter("BUFFER", "number", 0.5, 0, 100),),
    ),
    _formula(
        "builtin-min-amount",
        "基础筛选 · 流动性",
        "{当日累计成交额，单位亿元。}\n成交额:DYNAINFO(10)/100000000;\n达标:成交额>=MIN_YI;",
        ("成交额",),
        ("达标",),
        (Parameter("MIN_YI", "number", 1, 0, 1000000),),
    ),
    _formula(
        "builtin-turnover-range",
        "行情技术 · 换手率",
        "{百分数；V 和 CAPITAL 单位手，以当前流通股本统一计算，历史均值不是当时股本口径。}\n"
        "实时换手:DYNAINFO(8)/CAPITAL*100;\n末根换手:V/CAPITAL*100;\n前期均值:REF(MA(V,N),1)/CAPITAL*100;",
        ("实时换手", "末根换手", "前期均值"),
        parameters=(_period("N", 5),),
    ),
    _formula(
        "builtin-turnover-surge",
        "行情技术 · 换手放大",
        "{同一当前流通股本口径下换手倍数等于成交量倍数；末根对比此前 N 根，不含末根。}\n倍数:V/REF(MA(V,N),1);",
        ("倍数",),
        parameters=(_period("N", 5),),
    ),
    _formula(
        "builtin-previous-volume-ratio",
        "行情技术 · 前一根成交量倍数",
        "{量比为前一根成交量除以更早 N 根均量，不是盘中分时量比。均量不含前一根及末根，至少需要 N+2 根 K 线。}\n"
        "{前一根相对输入窗口而言，日线盘中不含进行中 K 线时会再跳过最近一个已完成交易日。}\n"
        "量比:REF(V,1)/REF(MA(V,N),2);",
        ("量比",),
        parameters=(_period("N", 5),),
    ),
    _formula(
        "builtin-n-day-change",
        "行情技术 · N 周期涨幅",
        "{末根相对 N 根前的变化百分数；周期、复权及进行中 K 线由使用处确定。}\n涨幅:(C/REF(C,N)-1)*100;",
        ("涨幅",),
        parameters=(_period("N", 5),),
    ),
    _formula(
        "builtin-drawdown-from-n-high",
        "行情技术 · 距 N 周期高点回撤",
        "{近 N 根含末根，回撤为正百分数。}\n回撤:(1-C/HHV(H,N))*100;",
        ("回撤",),
        parameters=(_period("N", 20),),
    ),
    _formula(
        "builtin-ma-bull",
        "行情技术 · 均线多头排列",
        "{参数按短、中、长设置；严格大于，均线相等不算多头。}\n"
        "短线:MA(C,FAST);\n中线:MA(C,MID);\n长线:MA(C,SLOW);\n多头:短线>中线 AND 中线>长线;",
        ("短线", "中线", "长线"),
        ("多头",),
        (_period("FAST", 5), _period("MID", 10), _period("SLOW", 20)),
    ),
    _formula(
        "builtin-macd-cross",
        "行情技术 · MACD 金叉与死叉",
        "{金叉、死叉表示最近 WITHIN 根 K 线内至少发生一次交叉（含末根）；WITHIN=1 时只检查末根。}\n"
        "{零轴上金叉要求交叉当根 DIF>0；递推使用所选历史窗口。}\n"
        "DIF:EMA(C,SHORT)-EMA(C,LONG);\nDEA:EMA(DIF,SIGNAL);\n柱值:2*(DIF-DEA);\n"
        "金叉:COUNT(CROSS(DIF,DEA),WITHIN)>0;\n死叉:COUNT(CROSS(DEA,DIF),WITHIN)>0;\n"
        "零轴上金叉:COUNT(CROSS(DIF,DEA) AND DIF>0,WITHIN)>0;",
        ("DIF", "DEA", "柱值"),
        ("金叉", "死叉", "零轴上金叉"),
        (_period("SHORT", 12), _period("LONG", 26), _period("SIGNAL", 9), _period("WITHIN", 1)),
    ),
    _formula(
        "builtin-kdj",
        "行情技术 · KDJ",
        "{N 根最高最低相等时 RSV=50；K/D/J 可分别筛选或排序。}\n"
        "{金叉、死叉表示最近 WITHIN 根 K 线内至少发生一次交叉（含末根）；WITHIN=1 时只检查末根。}\n"
        "低点:=LLV(L,N);\n价差:=HHV(H,N)-低点;\nRSV:=IF(价差=0,50,(C-低点)/价差*100);\n"
        "K:SMA(RSV,3,1);\nD:SMA(K,3,1);\nJ:3*K-2*D;\n"
        "金叉:COUNT(CROSS(K,D),WITHIN)>0;\n死叉:COUNT(CROSS(D,K),WITHIN)>0;",
        ("K", "D", "J"),
        ("金叉", "死叉"),
        (_period("N", 9), _period("WITHIN", 1)),
    ),
    _formula(
        "builtin-rsi",
        "行情技术 · RSI",
        "{Wilder 平滑，周期 N；连续无涨跌时 RSI=50，范围 0 至 100。}\n"
        "变化:=C-REF(C,1);\n分母:=SMA(ABS(变化),N,1);\nRSI:IF(分母=0,50,SMA(MAX(变化,0),N,1)/分母*100);",
        ("RSI",),
        parameters=(_period("N", 6),),
    ),
    _formula(
        "builtin-boll-position",
        "行情技术 · 布林带位置",
        "{STD 为估算标准差，分母 N-1；位置 0 下轨、50 中轨、100 上轨，轨道重合时不可计算。}\n"
        "中轨:MA(C,N);\n带宽:=MULT*STD(C,N);\n上轨:中轨+带宽;\n下轨:中轨-带宽;\n位置:(C-下轨)/(上轨-下轨)*100;",
        ("中轨", "上轨", "下轨", "位置"),
        parameters=(Parameter("N", "integer", 20, 2, 10000), Parameter("MULT", "number", 2, 0.01, 100)),
    ),
    _formula(
        "builtin-volume-breakout",
        "形态信号 · 放量突破",
        "放量突破:V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1);",
        signals=("放量突破",),
        parameters=(_period("N", 20), Parameter("MULT", "number", 2, 0, 10000)),
    ),
    _formula(
        "builtin-signal-ma-breakout",
        "形态信号 · 突破 N 周期均线",
        "{末根收盘高于 N 周期均线，上一根收盘小于或等于当时的均线；持续站在线上不重复触发。}\n突破:CROSS(C,MA(C,N));",
        signals=("突破",),
        parameters=(_period("N", 5),),
    ),
    _formula(
        "builtin-position-return",
        "持仓条件 · 持仓收益率",
        "{仅持仓上下文；相对剩余含费成本的百分数，盈利为正、亏损为负；筛选方向和阈值由工作流设置。}\n"
        "收益率:持仓收益率;",
        ("收益率",),
    ),
    _formula(
        "builtin-position-held-days",
        "持仓条件 · 持有交易日数",
        "{仅持仓上下文；「天数」按交易日计，不是自然日。按最早剩余批次计算，买入当天为 0。"
        "需要到点检查时设置工作流调度。}\n"
        "天数:持有交易日数;\n达标:天数>=N;",
        ("天数",),
        ("达标",),
        (_period("N", 3),),
    ),
    _formula(
        "builtin-vwap-deviation",
        "行情技术 · 均价偏离",
        "{当日累计成交额元除以成交股数；DYNAINFO(8) 单位手，无成交不可计算。"
        "偏离为百分数，高于为正、低于为负；筛选方向和阈值由工作流设置。}\n"
        "均价:DYNAINFO(10)/(DYNAINFO(8)*100);\n偏离:(DYNAINFO(7)/均价-1)*100;",
        ("均价", "偏离"),
    ),
    _formula(
        "builtin-below-ma",
        "行情技术 · 低于均线",
        "{日均线请选择日线、不复权；现价低于窗口末根均线超过 BUFFER 才触发，不要求刚发生下穿。}\n"
        "均线:CONST(MA(C,N));\n偏离:(DYNAINFO(7)/均线-1)*100;\n低于:DYNAINFO(7)<均线*(1-BUFFER/100);",
        ("均线", "偏离"),
        ("低于",),
        (_period("N", 5), Parameter("BUFFER", "number", 0, 0, 100)),
    ),
    _formula(
        "builtin-intraday-drawdown",
        "行情技术 · 日内高点回撤",
        "{相对当天实际最高价的回撤百分数；筛选方向和阈值由工作流设置。}\n回撤:(1-DYNAINFO(7)/DYNAINFO(5))*100;",
        ("回撤",),
    ),
    _formula(
        "builtin-position-intraday-drawdown",
        "持仓条件 · 日内浮盈回撤",
        "{仅持仓上下文；当天最高价相对当前成本浮盈达到 MIN_PROFIT，且回撤达到 PCT，均含等号。"
        "当天高点可能在买入之前，不代表买入以来最高价。}\n"
        "高点浮盈:(DYNAINFO(5)/持仓成本价-1)*100;\n回撤:(1-DYNAINFO(7)/DYNAINFO(5))*100;\n"
        "达标:DYNAINFO(5)>=持仓成本价*(1+MIN_PROFIT/100) AND DYNAINFO(7)<=DYNAINFO(5)*(1-PCT/100);",
        ("高点浮盈", "回撤"),
        ("达标",),
        (Parameter("PCT", "number", 3, 0.01, 100), Parameter("MIN_PROFIT", "number", 2, 0, 10000)),
    ),
)
