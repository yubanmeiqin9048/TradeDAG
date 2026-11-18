"""
启动时一次读取可信本地 Python 定义；不热加载，不提供在线编辑或沙箱。
"""

from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from contracts.factors import FactorDefinition, SelectionPlan


@dataclass(frozen=True)
class LoadFailure:
    """
    脱敏的单文件加载问题，仅阻断相关引用。
    """

    file: str
    reason: str


def load(
    directory: Path,
) -> tuple[tuple[FactorDefinition, ...], tuple[SelectionPlan, ...], tuple[LoadFailure, ...], str]:
    """
    读取固定目录的 FACTOR 或 PLAN 定义；单文件失败只影响相关引用。
    """
    definitions = []
    plans = []
    failures = []
    digest = sha256()
    if not directory.is_dir():
        return (), (), (), ""
    for path in sorted(directory.glob("*.py")):
        try:
            namespace: dict[str, object] = {"__file__": str(path), "__name__": f"local_factor_{path.stem}"}
            # 固定目录由本机用户信任，启动执行是明示合同，不提供沙箱。
            source = path.read_text(encoding="utf-8")
            exec(compile(source, str(path), "exec"), namespace)  # noqa: S102
            definition = namespace.get("FACTOR")
            plan = namespace.get("PLAN")
            if isinstance(definition, FactorDefinition) and plan is None:
                definitions.append(replace(definition, custom=True))
                digest.update(f"{path.name}\0{source}\0".encode())
            elif isinstance(plan, SelectionPlan) and definition is None:
                plans.append(replace(plan, code_digest=sha256(source.encode()).hexdigest()))
            else:
                raise TypeError
        except Exception:  # noqa: BLE001 — 用户代码异常类型不封闭，必须隔离单文件失败。
            failures.append(LoadFailure(path.name, "可信本地因子或选股方案加载失败。"))
    return tuple(definitions), tuple(plans), tuple(failures), digest.hexdigest() if definitions else ""
