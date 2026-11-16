"""
启动时一次读取可信本地 Python 定义；不热加载，不提供在线编辑或沙箱。
"""

from dataclasses import dataclass, replace
from pathlib import Path

from contracts.factors import FactorDefinition


@dataclass(frozen=True)
class LoadFailure:
    """
    脱敏的单文件加载问题，仅阻断相关引用。
    """

    file: str
    reason: str


def load(directory: Path) -> tuple[tuple[FactorDefinition, ...], tuple[LoadFailure, ...]]:
    """
    读取固定目录的 FACTOR 定义；单文件失败不阻断其他定义或管理能力。
    """
    definitions = []
    failures = []
    if not directory.is_dir():
        return (), ()
    for path in sorted(directory.glob("*.py")):
        try:
            namespace: dict[str, object] = {"__file__": str(path), "__name__": f"local_factor_{path.stem}"}
            # 固定目录由本机用户信任，启动执行是明示合同，不提供沙箱。
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)  # noqa: S102
            definition = namespace["FACTOR"]
            if not isinstance(definition, FactorDefinition):
                raise TypeError
            definitions.append(replace(definition, custom=True))
        except Exception:  # noqa: BLE001 — 用户代码异常类型不封闭，必须隔离单文件失败。
            failures.append(LoadFailure(path.name, "可信本地因子加载失败，相关配置不可激活。"))
    return tuple(definitions), tuple(failures)
