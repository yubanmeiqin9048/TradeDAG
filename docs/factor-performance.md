# 因子性能优化与复测

2026-12-03 完成计算、输入采集和调度路径优化。比较基线为 `ce9e6fe` 中的求值器及编译校验器。

## 已实施范围

1. 编译计划：按完整定义、所选输出、参数、输入规范及数值类型缓存，最多保留 256 项；调用者取得独立映射，公式结果仍由单轮缓存独占。
2. 有限窗口：先验证完整输入，再按依赖裁剪计算长度。EMA、SMA、累计 SUM、动态 SUM 和 BARSCOUNT 等仍保留配置的全部历史窗口。
3. 序列分配：当前值与常量按标量广播，历史字段别名共用转换后的列；运算分派移至循环外，减少逐格临时列表。
4. 滚动计算：固定周期 MA、SUM、COUNT、HHV、LLV、STD 及 LONGCROSS 改为滚动扫描。标准差保留样本分母 N-1，使用补偿累加和周期重建；严重抵消、平方下溢等极端输入回退到稳定参考算法。动态 SUM 的可变窗口仍使用原计算路径。
5. 历史缓存：默认按估算的 64 MiB 预算淘汰；同证券、同口径、同截止桶的大窗口可服务小窗口。刷新创建新输入，已交付历史和时间戳保持固定。
6. 批量输入：快照与股本每批最多 80 股，只采集所需字段；因子快照不请求五档，名称不附带停牌请求，股本当日复用。证券身份异常属于公共失败，缺证券逐项返回；到期判断使用原始接收时点。
7. 调度与筛选：先固定历史及辅助事实，最后合批实时报价；依赖、条件与快照绑定只计算一次，名称索引避免逐成员扫描事实集合。

## 离线测量

Windows / Python 3.14.10；同进程交替运行修改前后实现，同一证券、500 根 K 线、全部输出。每个实现预热一次，测量 5 组，每组重复 30 次，取组均值的中位数。包含输入校验，不包含网络、排队和持久化。

| 公式 | 修改前（毫秒/次） | 修改后（毫秒/次） | 加速倍数 |
| --- | ---: | ---: | ---: |
| 排除板块 | 0.862 | 0.435 | 1.98 |
| MACD | 14.710 | 6.999 | 2.10 |
| KDJ | 15.896 | 7.756 | 2.05 |
| 布林带 | 24.961 | 0.652 | 38.31 |

这是固定离线样本上的求值性能，不能直接代表完整任务加速。批量采集使用 SDK 替身验证：161 股分为 80、80、1 三次快照请求，重复证券去重，缓存命中无需再次请求。尚未测量真实网络下的端到端耗时。

在仓库根目录复测当前实现：

```powershell
.\.venv\Scripts\python.exe -m tests.benchmark_factors --samples 5 --iterations 30
```

基准入口为 [tests/benchmark_factors.py](../tests/benchmark_factors.py)。机器负载会影响耗时，自动回归使用输出一致性和实际工作量检查，不设毫秒阈值。

## 验证记录

- 修改前后 624 组内置因子随机输入及缺失输入对照通过；浮点值按绝对误差 `1e-9` 加相对误差 `1e-11` 比较，错误对象按完整内容比较。
- 全量 `pytest -q --tb=short`：707 项通过，4 条已有 pandas 弃用警告。随后补充极小波动回归并修正平方下溢，相关因子及批量行情测试 202 项通过。
- 规定目标的 `ruff check`、`ruff format --check` 和 `ty check --python .venv/Scripts/python.exe` 通过；`git diff --check` 通过。
- 本机虚拟环境解释器写临时文件受到限制，因此 pytest 使用同版本基础 Python 加载项目虚拟环境依赖；启动器用例所需的 `sys.prefix` 与 `sys.exec_prefix` 指向项目虚拟环境。没有修改产品启动器或测试断言来绕过检查。

本机复现上述全量测试环境的命令：

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) '.venv\Lib\site-packages'
$env:PYTHONIOENCODING = 'utf-8'
& 'C:\Users\Administrator\AppData\Local\Programs\Python\Python314\python.exe' -c "import sys; from pathlib import Path; sys.prefix = sys.exec_prefix = str(Path('.venv').resolve()); import pytest; raise SystemExit(pytest.main(['-q', '--tb=short']))"
```
