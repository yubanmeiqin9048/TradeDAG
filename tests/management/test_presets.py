"""
因子预设的本机文件存储、参数校验、引用计数和 HTTP 生命周期。
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from contracts.configuration import FactorConfiguration
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.management import FactorPreset
from factors.registry import FactorRegistry
from management.api import create_app
from management.presets import FactorPresetStore
from pools.service import PoolService
from tests.core.test_buying import buying_scenario

ORIGIN = {"origin": "http://127.0.0.1:8765"}


def test_preset_store_round_trip_update_and_delete(tmp_path: Path) -> None:
    store = FactorPresetStore(tmp_path / "factor-presets.json")
    saved = store.save(
        FactorPreset(
            "preset-1",
            "标准",
            "volume_ratio",
            (("period", Decimal(5)), ("threshold", Decimal(2))),
            "常用量比条件",
        )
    )
    assert saved.updated_at is not None
    assert store.read() == (saved,)
    renamed = store.save(replace(saved, name="宽松"))
    assert store.read() == (renamed,)
    store.delete("preset-1")
    assert store.read() == ()


def test_preset_store_rejects_duplicate_name_and_missing_delete(tmp_path: Path) -> None:
    store = FactorPresetStore(tmp_path / "factor-presets.json")
    parameters = (("period", Decimal(5)), ("threshold", Decimal(2)))
    store.save(FactorPreset("preset-1", "标准", "volume_ratio", parameters))
    with pytest.raises(ContractViolation):
        store.save(
            FactorPreset("preset-2", "标准", "volume_ratio", (("period", Decimal(10)), ("threshold", Decimal(3))))
        )
    with pytest.raises(ContractViolation):
        store.delete("missing")


def test_preset_store_does_not_guess_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "factor-presets.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(StorageUnavailable):
        FactorPresetStore(path).read()


def test_factor_library_presets_validate_and_count_usage(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    registry = FactorRegistry()
    core = scenario.application(pools=PoolService(scenario.candidates, registry), catalog=registry)
    client = TestClient(
        create_app(core, presets=FactorPresetStore(tmp_path / "factor-presets.json")),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 1234),
    )
    library = client.get("/api/factors").json()
    assert len(library["factors"]) == 7
    assert library["presets"] == []

    payload = {
        "name": "标准",
        "factor_id": "volume_ratio",
        "parameters": {"period": 5, "threshold": 2},
        "note": "常用量比条件",
    }
    created = client.post("/api/factors/presets", json=payload, headers=ORIGIN)
    assert created.status_code == 201
    preset = created.json()["presets"][0]
    assert preset["factor_id"] == "volume_ratio"
    assert preset["parameters"] == {"period": "5", "threshold": "2"}
    assert preset["usage"] == []

    config = scenario.snapshot.configuration
    assert config is not None
    core.save_pool(
        "pool-1",
        replace(
            config,
            source="auction_long",
            factors=(FactorConfiguration("volume_ratio", True, (("period", Decimal(5)), ("threshold", Decimal(2)))),),
        ),
    )
    usage = client.get("/api/factors").json()["presets"][0]["usage"]
    assert usage == [{"pool_id": "pool-1", "pool_name": "买入池", "combination_id": None}]

    invalid = client.post(
        "/api/factors/presets",
        json={
            "name": "坏阈值",
            "factor_id": "volume_ratio",
            "parameters": {"period": 5, "threshold": -1},
        },
        headers=ORIGIN,
    )
    assert invalid.status_code == 422

    duplicate = client.post(
        "/api/factors/presets",
        json={
            "name": "标准",
            "factor_id": "volume_ratio",
            "parameters": {"period": 10, "threshold": 3},
        },
        headers=ORIGIN,
    )
    assert duplicate.status_code == 422
    assert "body.name" in duplicate.json()["fields"]

    updated = client.put(
        f"/api/factors/presets/{preset['preset_id']}",
        json={
            "name": "宽松",
            "factor_id": "volume_ratio",
            "parameters": {"period": 10, "threshold": 3},
            "note": "放宽观察",
        },
        headers=ORIGIN,
    )
    assert updated.status_code == 200
    assert updated.json()["presets"][0]["name"] == "宽松"
    assert updated.json()["presets"][0]["usage"] == []

    deleted = client.delete(f"/api/factors/presets/{preset['preset_id']}", headers=ORIGIN)
    assert deleted.status_code == 200
    assert deleted.json()["presets"] == []
    storage.close()
