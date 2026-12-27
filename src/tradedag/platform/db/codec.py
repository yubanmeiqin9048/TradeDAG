from __future__ import annotations

import json
from functools import cache
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import to_jsonable_python


def canonical_json(value: object, *, adapter: TypeAdapter[Any] | None = None) -> str:
    """
    将合同模型或可序列化值编码为键序稳定、禁止 NaN 的规范化 JSON 文本。

    :param value: 待序列化的模型或 Python 值。
    :param adapter: 可选的 Pydantic TypeAdapter；未提供时使用 pydantic_core 通用转换。
    :return: UTF-8 规范化 JSON 字符串。
    """
    payload = adapter.dump_python(value, mode="json") if adapter is not None else to_jsonable_python(value)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


@cache
def _cached_adapter(model: type[Any]) -> TypeAdapter[Any]:
    return TypeAdapter(model)


def load_json[T](model: type[T], data: str) -> T:
    """
    使用缓存的 TypeAdapter 将 JSON 文本校验并反序列化为目标类型。

    :param model: 目标合同类型。
    :param data: 待解析的 JSON 文本。
    :return: 反序列化后的目标对象。
    """
    return _cached_adapter(model).validate_json(data)


__all__ = [
    "canonical_json",
    "load_json",
]
