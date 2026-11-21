"""
工作台初始化时提供的可编辑样例，文本与默认参数来自 #107 最终决议。
"""

from contracts.workbench.formulas import Definition, Output, Parameter


def _period(name: str, default: int) -> Parameter:
    return Parameter(name, "integer", default, 1, 10000)


SAMPLES = (
    Definition(
        "ma-cross",
        "均线与金叉",
        "快线:MA(C,FAST);\n慢线:MA(C,SLOW);\n金叉:CROSS(快线,慢线);",
        (_period("FAST", 5), _period("SLOW", 20)),
        (Output("快线", "number"), Output("慢线", "number"), Output("金叉", "signal")),
    ),
    Definition(
        "macd",
        "MACD",
        "DIF:EMA(C,SHORT)-EMA(C,LONG);\nDEA:EMA(DIF,SIGNAL);\nMACD:2*(DIF-DEA);",
        (_period("SHORT", 12), _period("LONG", 26), _period("SIGNAL", 9)),
        tuple(Output(name, "number") for name in ("DIF", "DEA", "MACD")),
    ),
    Definition(
        "kdj",
        "KDJ",
        "低点:=LLV(L,N);\n区间:=HHV(H,N)-低点;\nRSV:=IF(区间=0,50,(C-低点)/区间*100);\nK:SMA(RSV,3,1);\nD:SMA(K,3,1);\nJ:3*K-2*D;",
        (_period("N", 9),),
        tuple(Output(name, "number") for name in ("K", "D", "J")),
    ),
    Definition(
        "volume-breakout",
        "放量突破",
        "放量突破:V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1);",
        (_period("N", 20), Parameter("MULT", "number", 2, 0, 10000)),
        (Output("放量突破", "signal"),),
    ),
)
