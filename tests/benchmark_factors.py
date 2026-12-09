"""
离线因子性能基线：固定 500 根 K 线、选取全部输出，预热后测量每组均值的中位数。
以 python -m tests.benchmark_factors 运行；不读取外部行情，也不复用因子结果。
"""

import argparse
from dataclasses import replace
from statistics import median
from time import perf_counter

from factors.engine import evaluate, matches
from tests.test_formula_engine import CATALOG, fixture


def main() -> None:
    """
    输出各公式的每次求值毫秒数；包含输入校验，不包含网络、排队和持久化。
    """
    parser = argparse.ArgumentParser(description="测量固定离线输入上的因子求值耗时")
    parser.add_argument("--iterations", type=int, default=30, help="每组重复求值次数，须为正整数")
    parser.add_argument("--samples", type=int, default=3, help="测量组数，须为正整数")
    args = parser.parse_args()
    if args.iterations < 1 or args.samples < 1:
        parser.error("重复次数和测量组数须为正整数")
    print("公式,输出数,每次求值毫秒")
    for key in ("builtin-exclude-board", "builtin-macd-cross", "builtin-kdj", "builtin-boll-position"):
        definition = CATALOG[key]
        snapshot, inputs = fixture(definition, definition.outputs[0].name if definition.outputs else None, 500)
        snapshot = replace(snapshot, use=replace(snapshot.use, outputs=tuple(o.name for o in definition.outputs)))
        compute = evaluate if definition.outputs else matches
        compute(snapshot, inputs)
        measurements = []
        for _ in range(args.samples):
            start = perf_counter()
            for _ in range(args.iterations):
                compute(snapshot, inputs)
            measurements.append((perf_counter() - start) * 1000 / args.iterations)
        print(f"{key},{len(snapshot.use.outputs)},{median(measurements):.3f}")


if __name__ == "__main__":
    main()
