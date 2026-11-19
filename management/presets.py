"""
本机因子预设库：命名参数模板，应用时显式写入股池配置。
"""

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from contracts.errors import ContractViolation, StorageUnavailable
from contracts.management import FactorPreset

_VERSION = 1


class FactorPresetStore:
    """
    单一 JSON 文件的预设库；写入使用临时文件替换，读取失败不猜测内容。
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> tuple[FactorPreset, ...]:
        """
        读取全部预设；文件不存在表示空库，格式错误抛出 StorageUnavailable。
        """
        if not self._path.is_file():
            return ()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != _VERSION:
                raise ValueError
            items = raw.get("presets")
            if not isinstance(items, list):
                raise TypeError
            return tuple(self._decode(item) for item in items)
        except (OSError, ValueError, TypeError, KeyError, InvalidOperation):
            raise StorageUnavailable("因子预设文件无法读取，请检查本机文件后重试。") from None

    def save(self, preset: FactorPreset) -> FactorPreset:
        """
        新增或按 preset_id 替换；同一因子下名称重复时拒绝。
        """
        current = list(self.read())
        if any(
            item.preset_id != preset.preset_id and item.factor_id == preset.factor_id and item.name == preset.name
            for item in current
        ):
            raise ContractViolation("同一因子下预设名称重复。", fields=("name",))
        saved = replace(preset, updated_at=datetime.now(UTC))
        self._write([item for item in current if item.preset_id != preset.preset_id] + [saved])
        return saved

    def delete(self, preset_id: str) -> None:
        """
        删除指定预设；不存在时抛出 ContractViolation。
        """
        current = list(self.read())
        remaining = [item for item in current if item.preset_id != preset_id]
        if len(remaining) == len(current):
            raise ContractViolation("预设不存在。", fields=("preset_id",))
        self._write(remaining)

    def _write(self, presets: list[FactorPreset]) -> None:
        payload = {"version": _VERSION, "presets": [self._encode(item) for item in presets]}
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f"{self._path.name}.tmp")
        try:
            temporary.write_text(f"{text}\n", encoding="utf-8")
            temporary.replace(self._path)
        except OSError:
            raise StorageUnavailable("因子预设保存失败，请检查本机目录权限。") from None

    @staticmethod
    def _encode(preset: FactorPreset) -> dict[str, object]:
        return {
            "preset_id": preset.preset_id,
            "name": preset.name,
            "factor_id": preset.factor_id,
            "parameters": {key: str(number) for key, number in preset.parameters},
            "note": preset.note,
            "updated_at": preset.updated_at.isoformat() if preset.updated_at else None,
        }

    @staticmethod
    def _decode(item: object) -> FactorPreset:
        if not isinstance(item, dict):
            raise TypeError
        preset_id, name, factor_id = item.get("preset_id"), item.get("name"), item.get("factor_id")
        parameters, note, updated = item.get("parameters"), item.get("note", ""), item.get("updated_at")
        if (
            not isinstance(preset_id, str)
            or not preset_id
            or not isinstance(name, str)
            or not name
            or not isinstance(factor_id, str)
            or not factor_id
            or not isinstance(parameters, dict)
            or not isinstance(note, str)
            or not (updated is None or isinstance(updated, str))
        ):
            raise ValueError
        values = []
        for key, value in parameters.items():
            if not isinstance(key, str) or not key or not isinstance(value, str):
                raise ValueError
            number = Decimal(value)
            if not number.is_finite():
                raise ValueError
            values.append((key, number))
        return FactorPreset(
            preset_id,
            name,
            factor_id,
            tuple(values),
            note,
            datetime.fromisoformat(updated) if updated else None,
        )
