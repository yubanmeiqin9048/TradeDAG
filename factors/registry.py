"""
内置和可信本地定义的唯一注册表及股池配置校验，不依赖行情或存储。
"""

import re
from pathlib import Path
from types import MappingProxyType

from contracts.configuration import FactorConfiguration
from contracts.errors import ContractViolation
from contracts.factors import FactorCatalog, FactorCatalogItem
from factors.builtin import definitions
from factors.config import validate_parameters
from factors.loader import LoadFailure, load


class FactorRegistry:
    """
    显式启动构造时加载一次；重复标识全部失效，无关定义继续可用。
    """

    def __init__(self, directory: Path | None = None) -> None:
        local, failed = load(directory) if directory is not None else ((), ())
        registered = {}
        blocked: set[str] = set()
        failures = list(failed)
        for definition in (*definitions(), *local):
            key = definition.factor_id
            if (
                not isinstance(key, str)
                or re.fullmatch(r"[a-zA-Z0-9_.-]+", key) is None
                or not isinstance(definition.name, str)
                or not definition.name.strip()
                or not all(
                    callable(callback)
                    for callback in (definition.validate_parameters, definition.requirements, definition.evaluate)
                )
            ):
                failures.append(LoadFailure("", "可信本地因子定义非法。"))
                continue
            if key in registered or key in blocked:
                registered.pop(key, None)
                blocked.add(key)
                failures.append(LoadFailure(key, "因子标识重复，所有同名定义均不可用。"))
                continue
            registered[key] = definition
        self.definitions = MappingProxyType(registered)
        self.failures = tuple(failures)

    def validate(self, factors: tuple[FactorConfiguration, ...]) -> None:
        """
        标识不存在、重复或启用参数非法抛 ContractViolation；禁用项可无参数。
        """
        seen: set[str] = set()
        for index, factor in enumerate(factors):
            prefix = f"factors.{index}"
            if factor.factor_id in seen or factor.factor_id not in self.definitions:
                raise ContractViolation("因子标识不存在、加载失败或重复。", fields=(f"{prefix}.factor_id",))
            seen.add(factor.factor_id)
            parameters = dict(factor.parameters)
            if type(factor.enabled) is not bool or len(parameters) != len(factor.parameters):
                raise ContractViolation("因子启停或参数键非法。")
            validate_parameters(parameters)
            if factor.enabled:
                try:
                    self.definitions[factor.factor_id].validate_parameters(MappingProxyType(parameters))
                except Exception:  # noqa: BLE001 — 本地校验器失败只阻断相关配置，并隐藏原始错误。
                    required = tuple(key for key, _, _ in self.definitions[factor.factor_id].parameters)
                    missing = tuple(key for key in required if key not in parameters)
                    fields = tuple(f"{prefix}.parameters.{key}" for key in (missing or required)) or (
                        f"{prefix}.parameters",
                    )
                    raise ContractViolation(f"{factor.factor_id}：启用参数非法或缺失。", fields=fields) from None

    def catalog(self) -> FactorCatalog:
        """
        返回启动加载元数据，管理不执行因子回调。
        """
        return FactorCatalog(
            tuple(
                FactorCatalogItem(item.factor_id, item.name, item.custom, item.parameters)
                for item in self.definitions.values()
            ),
            tuple((failure.file, failure.reason) for failure in self.failures),
        )
