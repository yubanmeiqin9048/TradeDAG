"""
内置和可信本地定义的唯一注册表及股池配置校验，不依赖行情或存储。
"""

import re
from pathlib import Path
from types import MappingProxyType

from contracts.configuration import FactorConfiguration, PoolConfiguration, SelectionIdentity
from contracts.errors import ContractViolation
from contracts.factors import FactorCatalog, FactorCatalogItem, SelectionPlan
from factors.builtin import definitions
from factors.config import validate_parameters
from factors.configured_plan import PLAN_ID, PLAN_NAME, PLAN_VERSION, identity, parameters_for_metric
from factors.loader import LoadFailure, load


class FactorRegistry:
    """
    显式启动构造时加载一次；重复标识全部失效，无关定义继续可用。
    """

    def __init__(self, directory: Path | None = None, *, plans: tuple[SelectionPlan, ...] = ()) -> None:
        local, local_plans, failed, digest = load(directory) if directory is not None else ((), (), (), "")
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
        selected: dict[str, SelectionPlan] = {}
        blocked = {PLAN_ID}
        for plan in (*plans, *local_plans):
            key = plan.plan_id
            if (
                not isinstance(key, str)
                or re.fullmatch(r"[a-zA-Z0-9_.-]+", key) is None
                or not isinstance(plan.name, str)
                or not plan.name.strip()
                or not isinstance(plan.version, str)
                or not plan.version.strip()
                or not isinstance(plan.rules, tuple)
                or not plan.rules
                or any(not isinstance(rule, str) or not rule.strip() for rule in plan.rules)
                or not callable(plan.select)
            ):
                failures.append(LoadFailure("", "本地选股方案定义非法。"))
            elif key in selected or key in blocked:
                selected.pop(key, None)
                blocked.add(key)
                failures.append(LoadFailure(key, "选股方案标识重复或保留。"))
            else:
                selected[key] = plan
        self.plans = MappingProxyType(selected)
        self.failures = tuple(failures)
        self._digest = digest

    def selection_identity(self, configuration: PoolConfiguration | None) -> SelectionIdentity:
        """
        返回当前注册的规则和版本；未知方案不能激活。
        """
        if configuration is None or configuration.selection_plan == PLAN_ID:
            local_used = configuration is not None and any(
                item.enabled and item.factor_id in self.definitions and self.definitions[item.factor_id].custom
                for item in configuration.factors
            )
            return identity(configuration, self._digest if local_used else "")
        plan = self.plans.get(configuration.selection_plan)
        if plan is None:
            raise ContractViolation("选股方案不存在或加载失败。", fields=("selection_plan",))
        if configuration.factors or configuration.sort != "source":
            raise ContractViolation(
                "Python 方案在代码中声明筛选和排序，请清除表单筛选及排序。", fields=("selection_plan",)
            )
        return SelectionIdentity(plan.plan_id, plan.version, plan.rules, f"{plan.code_digest}:{self._digest}")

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
                    numeric = parameters_for_metric(factor)
                    self.definitions[factor.factor_id].validate_parameters(MappingProxyType(numeric))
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
            (
                (PLAN_ID, PLAN_VERSION, PLAN_NAME),
                *((item.plan_id, item.version, item.name) for item in self.plans.values()),
            ),
        )
