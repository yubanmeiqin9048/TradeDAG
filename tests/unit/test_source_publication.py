from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import cast

import pytest
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceReadMode, SourceStrategy

from tests.support.memory_uow import MemoryUnitOfWork
from tests.unit.test_strategy_catalog import END, START, Clock
from tradedag.formula._sql import FormulaStore
from tradedag.kernel.tx import UnitOfWork
from tradedag.kernel.types import Problem, Rejected, Security
from tradedag.platform.db.cluster import WorkbenchDatabase
from tradedag.platform.db.schema import expected_tables
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources import (
    CachedSourceSnapshot,
    EphemeralPublications,
    MemorySourceResponseStore,
    MultiSourceService,
    Publication,
    SourceHistoryCacheStore,
    SourcePluginEntry,
    SourcePublicationService,
    Strategy,
    StrategyGroup,
)

PLUGIN_ID = "fake_src"

STRATEGIES = (
    SourceStrategy("alpha", "策略甲"),
    SourceStrategy("beta", "策略乙"),
)


class FakeSourceReader:
    def __init__(
        self,
        handler: Callable[[str, date, datetime, tuple[ObservedMember, ...]], SourceObservation],
        *,
        catalog: tuple[SourceStrategy, ...] = STRATEGIES,
    ) -> None:
        self._handler = handler
        self._catalog = catalog
        self.modes: list[SourceReadMode] = []

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return self._catalog

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        mode: SourceReadMode = "live",
    ) -> SourceObservation:
        del as_of
        self.modes.append(mode)
        return self._handler(strategy_id, trading_date, deadline, observed)


def securities(*codes: str, name: str | None = "样本") -> tuple[Security, ...]:
    return tuple(Security("SH" if code.startswith(("6", "9")) else "SZ", code, name) for code in codes)


@pytest.fixture
def setup():
    clock = Clock()
    store = MemorySourceResponseStore()
    services: list[SourcePublicationService] = []

    def create(handler, *, plugin_id=PLUGIN_ID, catalog=STRATEGIES):
        service = SourcePublicationService(
            clock,
            FakeSourceReader(handler, catalog=catalog),
            plugin_id=plugin_id,
            store=store,
        )
        services.append(service)
        return service

    yield clock, create
    for service in services:
        service.close()


@pytest.fixture
def disk_setup(tmp_path):
    clock = Clock()
    cache_dir = tmp_path / "source_cache"
    stores: list[SourceHistoryCacheStore] = []
    initial_store = SourceHistoryCacheStore(cache_dir, synchronous="OFF")
    stores.append(initial_store)
    services: list[SourcePublicationService] = []

    def create(handler, *, plugin_id=PLUGIN_ID, catalog=STRATEGIES, reopen=False):
        target_store = SourceHistoryCacheStore(cache_dir, synchronous="OFF") if reopen else initial_store
        if reopen:
            stores.append(target_store)
        service = SourcePublicationService(
            clock,
            FakeSourceReader(handler, catalog=catalog),
            plugin_id=plugin_id,
            store=target_store,
        )
        services.append(service)
        return service

    yield clock, create
    for service in services:
        service.close()
    for store in stores:
        store.close()


def test_ephemeral_source_reader_respects_trial_deadline_and_earlier_publication_cutoff(setup):
    clock, create = setup
    deadlines = []
    cutoff = START + timedelta(seconds=20)

    def read(strategy_id, trading_date, deadline, observed):
        deadlines.append(deadline)
        return SourceObservation("pending", received_at=clock.now(), cutoff=cutoff)

    service = create(read)
    progress = EphemeralPublications()
    trial_deadline = START + timedelta(seconds=10)
    service.candidates_ephemeral(PLUGIN_ID, "alpha", START.date(), trial_deadline, progress)
    service.candidates_ephemeral(PLUGIN_ID, "alpha", START.date(), END, progress)
    assert deadlines == [trial_deadline, cutoff]


def test_close_drains_in_flight_ephemeral_read(setup):
    clock, create = setup
    entered = Event()
    release = Event()
    closed = Event()

    def slow_read(strategy_id, trading_date, deadline, observed):
        entered.set()
        assert release.wait(timeout=5)
        now = clock.now()
        return SourceObservation("complete", members=(Security("SZ", "000001"),), received_at=now, available_at=now)

    service = create(slow_read)
    progress = EphemeralPublications()
    worker = Thread(
        target=lambda: service.candidates_ephemeral(PLUGIN_ID, "alpha", START.date(), END, progress),
        daemon=True,
    )
    worker.start()
    assert entered.wait(timeout=5)
    closer = Thread(target=lambda: (service.close(), closed.set()), daemon=True)
    closer.start()
    assert not closed.wait(timeout=0.05)
    release.set()
    worker.join(timeout=5)
    closer.join(timeout=5)
    assert closed.is_set()


def test_publication_waits_merges_new_members_and_retries_without_exposing_partial_list(setup):
    clock, create = setup
    first = [f"00000{i}" for i in range(1, 6)]
    extra = ["000006", "000007"]
    calls = []
    seen_observed: list[tuple[ObservedMember, ...]] = []

    def read(strategy_id, trading_date, deadline, observed):
        calls.append(clock.now())
        seen_observed.append(observed)
        if clock.now() < START:
            return SourceObservation("pending", next_check_at=START, cutoff=END)
        step = len(calls) - 1
        if step == 1:
            return SourceObservation(
                "pending",
                members=securities(*first),
                received_at=clock.now(),
                next_check_at=clock.now() + timedelta(seconds=10),
                cutoff=END,
            )
        if step == 2:
            return SourceObservation(
                "pending",
                members=securities(*first, name="新名"),
                received_at=clock.now(),
                next_check_at=clock.now() + timedelta(seconds=10),
                cutoff=END,
            )
        if step == 3:
            return SourceObservation(
                "pending",
                members=(),
                received_at=clock.now(),
                next_check_at=clock.now() + timedelta(seconds=10),
                cutoff=END,
            )
        if step == 4:
            return SourceObservation(
                "failed",
                problem=Problem("read_failed", "来源网络读取失败，等待重试。"),
                next_check_at=clock.now() + timedelta(seconds=10),
                cutoff=END,
            )
        if step == 5:
            return SourceObservation(
                "failed",
                problem=Problem("invalid", "候选响应格式不符，等待重试。"),
                next_check_at=clock.now() + timedelta(seconds=10),
                cutoff=END,
            )
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities(*extra),
            received_at=now,
            available_at=now,
            cutoff=END,
        )

    source = create(read)
    clock.at = START - timedelta(seconds=30)
    before = source.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert before.status == "pending" and before.next_check_at == START and source.observation is None
    assert source.candidates(PLUGIN_ID, "alpha", START.date(), END) == before and len(calls) == 1
    for i in range(5):
        clock.at = START + timedelta(seconds=10 * i)
        result = source.candidates(PLUGIN_ID, "alpha", START.date(), END)
        assert result.status == "pending" and result.members == () and result.snapshot_id is None
        assert result.next_check_at == clock.at + timedelta(seconds=10)
        if i >= 3:
            assert result.problem is not None
            assert result.problem.code == ("read_failed" if i == 3 else "invalid")
        assert source.candidates(PLUGIN_ID, "alpha", START.date(), END) == result
        assert len(calls) == i + 2
    clock.at += timedelta(seconds=10)
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert complete.status == "complete" and complete.problem is None and complete.snapshot_id
    assert complete.members == securities(*(first + extra))
    assert [security.name for security in complete.members] == ["新名"] * len(first) + ["样本"] * len(extra)
    assert all(member.security.name == "新名" for member in seen_observed[-1])
    assert all(m.first_seen_at == START for m in seen_observed[-1])
    observed_at = clock.at
    clock.at += timedelta(seconds=20)
    cached = source.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert cached.snapshot_id == complete.snapshot_id and cached.received_at == observed_at
    assert cached.members == complete.members and len(calls) == 7


def test_complete_empty_list_is_distinct_from_pending_and_failed(setup):
    clock, create = setup
    clock.at = END
    outcomes = [
        SourceObservation(
            "failed", problem=Problem("read_failed", "临时故障"), next_check_at=END + timedelta(seconds=10)
        ),
        SourceObservation(
            "pending", received_at=END + timedelta(seconds=10), next_check_at=END + timedelta(seconds=20)
        ),
        SourceObservation(
            "complete",
            members=(),
            received_at=END + timedelta(seconds=20),
            available_at=END + timedelta(seconds=20),
        ),
    ]
    source = create(lambda *_: outcomes.pop(0))
    deadline = END + timedelta(minutes=1)
    failed = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert failed.status == "pending" and failed.problem is not None and failed.problem.code == "read_failed"
    assert failed.snapshot_id is None and source.observation == (END, False)

    clock.at = failed.next_check_at
    pending = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert pending.status == "pending" and pending.problem is None and pending.snapshot_id is None
    assert source.observation == (END + timedelta(seconds=10), True)

    clock.at = pending.next_check_at
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert complete.status == "complete" and complete.members == () and complete.snapshot_id is not None
    assert complete.problem is None and source.observation == (END + timedelta(seconds=20), True)


def test_complete_without_valid_available_at_is_rejected_as_invalid(setup):
    clock, create = setup
    clock.at = END
    deadline = END + timedelta(minutes=1)
    bad_outcomes = [
        SourceObservation("complete", members=securities("000001"), received_at=END, available_at=None),
        SourceObservation(
            "complete",
            members=securities("000001"),
            received_at=END,
            available_at=END + timedelta(days=1),
        ),
    ]
    source = create(lambda *_: bad_outcomes.pop(0))
    first = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert first.status == "pending" and first.snapshot_id is None
    assert first.problem is not None and first.problem.code == "invalid"

    assert first.next_check_at is not None
    clock.at = first.next_check_at
    second = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert second.status == "pending" and second.snapshot_id is None
    assert second.problem is not None and second.problem.code == "invalid"


def test_partial_progress_and_completed_snapshot_survive_reopen_for_late_consumers(disk_setup):
    clock, create = disk_setup
    first = create(
        lambda *_: SourceObservation(
            "pending",
            members=securities("000001"),
            received_at=clock.now(),
            next_check_at=clock.now() + timedelta(seconds=10),
            cutoff=END,
        )
    )
    assert first.candidates(PLUGIN_ID, "alpha", START.date(), END).status == "pending"
    first.close()

    clock.at += timedelta(seconds=80)
    captured_observed: list[tuple[ObservedMember, ...]] = []

    def second_read(_strategy, _day, _deadline, observed):
        captured_observed.append(observed)
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities("000002"),
            received_at=now,
            available_at=now,
            cutoff=END,
        )

    second = create(second_read, reopen=True)
    complete = second.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert captured_observed == [(ObservedMember(Security("SZ", "000001"), START),)]
    assert captured_observed[0][0].security.name == "样本"
    assert complete.status == "complete" and complete.members == securities("000001", "000002")
    second.close()

    clock.at += timedelta(seconds=40)
    late = create(lambda *_: pytest.fail("完整共享快照不应重新请求"), reopen=True)
    cached = late.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert cached == complete
    assert [security.name for security in cached.members] == ["样本", "样本"]


def test_late_cold_consumer_cannot_invent_batches_and_new_after_window_read_replaces_partial(setup):
    clock, create = setup
    clock.at = END - timedelta(seconds=10)
    calls = []

    def read(_strategy, _day, _deadline, _observed):
        calls.append(clock.at)
        if clock.at < END:
            return SourceObservation(
                "pending",
                members=securities("000001", "000002"),
                received_at=clock.now(),
                next_check_at=END,
                cutoff=END,
            )
        now = clock.now()
        return SourceObservation(
            "complete",
            members=(),
            received_at=now,
            available_at=now,
            replace=True,
        )

    source = create(read)
    partial = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert partial.status == "pending" and partial.members == () and partial.cutoff == END
    clock.at = END
    with pytest.raises(Rejected) as expired:
        source.candidates(PLUGIN_ID, "alpha", START.date(), partial.cutoff)
    assert expired.value.problem.code == "timeout" and len(calls) == 1
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert complete.status == "complete" and complete.members == () and len(calls) == 2


def test_late_response_is_not_added_to_shared_progress(disk_setup):
    clock, create = disk_setup
    calls = []

    def late_read(_strategy, _day, _deadline, _observed):
        calls.append(clock.at)
        clock.at = END
        return SourceObservation(
            "pending",
            members=securities("000001", "000002"),
            received_at=clock.now(),
            next_check_at=END + timedelta(seconds=10),
            cutoff=END,
        )

    source = create(late_read)
    clock.at = END - timedelta(seconds=1)
    with pytest.raises(Rejected) as exc:
        source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert exc.value.problem.code == "timeout"
    source.close()

    clock.at += timedelta(seconds=10)
    seen_after_reopen: list[tuple[ObservedMember, ...]] = []

    def after_read(_strategy, _day, _deadline, observed):
        seen_after_reopen.append(observed)
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities("000003"),
            received_at=now,
            available_at=now,
        )

    reopened = create(after_read, reopen=True)
    complete = reopened.candidates(PLUGIN_ID, "alpha", START.date(), clock.at + timedelta(minutes=1))
    assert seen_after_reopen == [()]
    assert complete.members == (Security("SZ", "000003"),)


def test_short_consumer_timeout_preserves_shared_inflight_request_for_other_consumer(setup):
    clock, create = setup
    clock.at = END
    entered, release = Event(), Event()
    calls = []

    def slow_read(_strategy, _day, _deadline, _observed):
        calls.append(clock.at)
        entered.set()
        assert release.wait(3)
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities("000001"),
            received_at=now,
            available_at=now,
        )

    source = create(slow_read)
    with ThreadPoolExecutor(2) as pool:
        short = pool.submit(source.candidates, PLUGIN_ID, "alpha", START.date(), END + timedelta(seconds=0.1))
        assert entered.wait(2)
        long = pool.submit(source.candidates, PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
        try:
            clock.at = END + timedelta(seconds=0.1)
            with pytest.raises(Rejected) as expired:
                short.result(timeout=2)
            assert expired.value.problem.code == "timeout"
            assert not long.done() and len(calls) == 1
        finally:
            release.set()
        complete = long.result(timeout=2)
    assert complete.status == "complete" and len(calls) == 1
    cached = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert cached.snapshot_id == complete.snapshot_id and len(calls) == 1


def test_other_strategy_can_retry_while_first_waits_for_publication(setup):
    clock, create = setup
    clock.at = END
    deadline = END + timedelta(minutes=1)
    entered, release = Event(), Event()
    calls = []

    def read(strategy_id, _day, _deadline, _observed):
        calls.append(strategy_id)
        if strategy_id == "beta":
            entered.set()
            assert release.wait(3)
            return SourceObservation(
                "pending",
                members=(),
                received_at=clock.now(),
                next_check_at=END + timedelta(seconds=10),
            )
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities("000001"),
            received_at=now,
            available_at=now,
        )

    source = create(read)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(source.candidates, PLUGIN_ID, "beta", START.date(), deadline)
        try:
            assert entered.wait(2)
            deferred = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
            assert deferred.status == "pending" and deferred.members == () and deferred.snapshot_id is None
            assert deferred.cutoff == deadline and deferred.next_check_at == END + timedelta(milliseconds=100)
            assert calls == ["beta"]
        finally:
            release.set()
        waiting = first.result(timeout=2)

    assert waiting.status == "pending" and waiting.next_check_at == END + timedelta(seconds=10)
    clock.at = deferred.next_check_at
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert complete.status == "complete" and complete.members == (Security("SZ", "000001"),)
    assert complete.cutoff == deadline and complete.snapshot_id
    assert source.candidates(PLUGIN_ID, "beta", START.date(), deadline) == waiting
    assert calls == ["beta", "alpha"]


@pytest.mark.parametrize("change", ["plugin", "day", "strategy"])
def test_different_plugin_day_or_strategy_do_not_reuse_complete_snapshot(setup, change):
    clock, create = setup
    clock.at = END
    source = create(
        lambda *_: SourceObservation(
            "complete",
            members=securities("000001"),
            received_at=clock.now(),
            available_at=clock.now(),
        )
    )
    first = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    calls = []

    def second_read(strategy_id, trading_date, _deadline, _observed):
        calls.append((strategy_id, trading_date))
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities("000002"),
            received_at=now,
            available_at=now,
        )

    if change == "day":
        clock.at += timedelta(days=1)
    other_plugin = "other_src" if change == "plugin" else PLUGIN_ID
    other = create(second_read, plugin_id=other_plugin)
    result = other.candidates(
        other_plugin,
        "beta" if change == "strategy" else "alpha",
        clock.at.date(),
        clock.at + timedelta(minutes=1),
    )
    assert result.status == "complete" and result.members == (Security("SZ", "000002"),)
    assert result.snapshot_id != first.snapshot_id and len(calls) == 1


def test_multi_source_service_separates_identical_strategies_records_plugin_id_and_fails_on_missing() -> None:
    clock = Clock()
    clock.at = END
    store = MemorySourceResponseStore()
    dup_catalog = (SourceStrategy("top10", "精选十股"),)
    reader_a = FakeSourceReader(
        lambda *_: SourceObservation(
            "complete", members=securities("000001"), received_at=clock.now(), available_at=clock.now()
        ),
        catalog=dup_catalog,
    )
    reader_b = FakeSourceReader(
        lambda *_: SourceObservation(
            "complete", members=securities("000002"), received_at=clock.now(), available_at=clock.now()
        ),
        catalog=dup_catalog,
    )
    multi = MultiSourceService(
        clock,
        (
            SourcePluginEntry("plugin_a", "来源甲", reader=reader_a),
            SourcePluginEntry("plugin_b", "来源乙", reader=reader_b),
            SourcePluginEntry("plugin_broken", "故障来源", reader=None, reason="插件启动失败"),
        ),
        store=store,
    )
    try:
        assert multi.strategies() == (
            Strategy("plugin_a", "top10", "精选十股"),
            Strategy("plugin_b", "top10", "精选十股"),
        )
        assert multi.strategy_groups() == (
            StrategyGroup("plugin_a", "来源甲", True, None, (Strategy("plugin_a", "top10", "精选十股"),)),
            StrategyGroup("plugin_b", "来源乙", True, None, (Strategy("plugin_b", "top10", "精选十股"),)),
            StrategyGroup("plugin_broken", "故障来源", False, "插件启动失败", ()),
        )
        res_a = multi.candidates("plugin_a", "top10", START.date(), END + timedelta(minutes=1))
        res_b = multi.candidates("plugin_b", "top10", START.date(), END + timedelta(minutes=1))
        assert res_a.plugin_id == "plugin_a" and res_a.members == securities("000001")
        assert res_b.plugin_id == "plugin_b" and res_b.members == securities("000002")
        assert res_a.snapshot_id != res_b.snapshot_id

        snap_a = store.get_snapshot("plugin_a", "top10", START.date())
        snap_b = store.get_snapshot("plugin_b", "top10", START.date())
        assert snap_a is not None and snap_a.snapshot_id == res_a.snapshot_id
        assert snap_b is not None and snap_b.snapshot_id == res_b.snapshot_id

        with pytest.raises(Rejected) as unavailable:
            multi.candidates("plugin_broken", "top10", START.date(), END + timedelta(minutes=1))
        assert unavailable.value.problem.code == "read_failed"
        assert "插件启动失败" in unavailable.value.problem.message

        with pytest.raises(Rejected) as missing:
            multi.candidates("plugin_missing", "top10", START.date(), END + timedelta(minutes=1))
        assert missing.value.problem.code == "read_failed"
    finally:
        multi.close()


@pytest.mark.parametrize("failure", [RuntimeError, SystemExit, (None, "策略"), ("alpha", 17), ("  ", "策略")])
def test_strategy_catalog_failure_isolated_and_candidates_rejected(
    failure: type[BaseException] | tuple[object, object],
) -> None:
    class BrokenCatalog(FakeSourceReader):
        def strategies(self) -> tuple[SourceStrategy, ...]:
            if not isinstance(failure, tuple):
                raise failure("CANARY_CATALOG_FAILURE")
            strategy_id, name = failure
            return (SourceStrategy(cast(str, strategy_id), cast(str, name)),)

    def unexpected_read(
        _strategy: str, _day: date, _deadline: datetime, _observed: tuple[ObservedMember, ...]
    ) -> SourceObservation:
        pytest.fail("目录读取失败后不应读取候选")

    clock = Clock()
    multi = MultiSourceService(
        clock,
        (
            SourcePluginEntry("broken", "故障来源", BrokenCatalog(unexpected_read)),
            SourcePluginEntry(
                "valid",
                "正常来源",
                FakeSourceReader(unexpected_read, catalog=(SourceStrategy(" alpha ", ""),)),
            ),
        ),
    )
    try:
        assert multi.strategy_groups() == (
            StrategyGroup("broken", "故障来源", False, "读取插件策略目录失败", ()),
            StrategyGroup(
                "valid",
                "正常来源",
                True,
                None,
                (Strategy("valid", " alpha ", ""),),
            ),
        )
        with pytest.raises(Rejected) as exc:
            multi.candidates("broken", "alpha", START.date(), END)
        assert exc.value.problem == Problem("read_failed", "读取插件策略目录失败")
    finally:
        multi.close()


def test_source_reader_system_exit_completes_future_and_allows_prompt_close() -> None:
    clock = Clock()
    clock.at = END

    def exiting_read(
        _strategy: str, _day: date, _deadline: datetime, _observed: tuple[ObservedMember, ...]
    ) -> SourceObservation:
        raise SystemExit("CANARY_SOURCE_SYSTEM_EXIT")

    source = SourcePublicationService(clock, FakeSourceReader(exiting_read), plugin_id=PLUGIN_ID)
    closed = Event()

    def close() -> None:
        source.close()
        closed.set()

    try:
        with pytest.raises(Rejected) as exc:
            source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(seconds=0.3))
        assert exc.value.problem.code == "read_failed"
        assert "CANARY_SOURCE_SYSTEM_EXIT" not in exc.value.problem.message
    finally:
        closer = Thread(target=close, daemon=True)
        closer.start()
        closer.join(timeout=2)
    assert closed.is_set()


def test_source_publications_removed_from_main_workbench_schema() -> None:
    assert "source_publications" not in expected_tables(ALL_SCHEMA_COMPONENTS)


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_external_source_wait_keeps_database_available_and_runs_outside_transaction(kind: str, tmp_path: Path) -> None:
    clock = Clock()
    clock.at = END
    uow: UnitOfWork
    close_uow: Callable[[], None]
    if kind == "disk":
        db = replace(
            WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF"
        )
        uow, close_uow = db, lambda: None
    else:
        mem = MemoryUnitOfWork()
        uow, close_uow = mem, mem.close

    entered, release = Event(), Event()
    same_thread_tx_ok = Event()

    def blocking_read(
        _strategy: str, _day: date, _deadline: datetime, _observed: tuple[ObservedMember, ...]
    ) -> SourceObservation:
        with uow.read() as rtx:
            assert len(FormulaStore().list_definitions(rtx)) >= 0
        same_thread_tx_ok.set()
        entered.set()
        assert release.wait(timeout=5.0)
        now = clock.now()
        return SourceObservation(
            "complete",
            members=securities("000001"),
            received_at=now,
            available_at=now,
        )

    service = SourcePublicationService(
        clock,
        FakeSourceReader(blocking_read),
        plugin_id=PLUGIN_ID,
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            inflight = pool.submit(service.candidates, PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
            try:
                assert entered.wait(timeout=5.0)
                assert same_thread_tx_ok.is_set()
                with uow.read() as rtx:
                    assert len(FormulaStore().list_definitions(rtx)) >= 0
            finally:
                release.set()
            result = inflight.result(timeout=5.0)
        assert result.status == "complete"
        assert result.members == securities("000001")
    finally:
        service.close()
        close_uow()


def test_complete_empty_snapshot_persists_across_reopen_without_reread(disk_setup) -> None:
    clock, create = disk_setup
    clock.at = END
    first = create(lambda *_: SourceObservation("complete", members=(), received_at=clock.now(), available_at=END))
    complete = first.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert complete.status == "complete" and complete.members == () and complete.snapshot_id is not None
    first.close()

    clock.at += timedelta(seconds=30)
    reopened = create(lambda *_: pytest.fail("已持久化的合法空完整快照重开后不应重复读取"), reopen=True)
    cached = reopened.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert cached == complete


def test_duplicate_securities_and_empty_pending_do_not_increase_first_seen_batches(setup) -> None:
    clock, create = setup
    t0 = START
    t1 = START + timedelta(seconds=10)
    t2 = START + timedelta(seconds=20)
    t3 = START + timedelta(seconds=30)
    seen_observed: list[tuple[ObservedMember, ...]] = []
    responses = [
        SourceObservation(
            "pending",
            members=(
                Security("SZ", "000001", "旧名"),
                Security("SZ", "000001", "新名"),
                Security("SZ", "000001", " "),
                Security("SZ", "000002"),
            ),
            received_at=t0,
            next_check_at=t1,
            cutoff=END,
        ),
        SourceObservation(
            "pending",
            members=(),
            received_at=t1,
            next_check_at=t2,
            cutoff=END,
        ),
        SourceObservation(
            "pending",
            members=(Security("SZ", "000002", "补充名称"), Security("SZ", "000001")),
            received_at=t2,
            next_check_at=t3,
            cutoff=END,
        ),
        SourceObservation(
            "complete",
            members=securities("000002", "000003", name=None),
            received_at=t3,
            available_at=t3,
            cutoff=END,
        ),
    ]

    def read(_strategy, _day, _deadline, observed):
        seen_observed.append(observed)
        return responses.pop(0)

    source = create(read)
    for ts in (t0, t1, t2):
        clock.at = ts
        pending = source.candidates(PLUGIN_ID, "alpha", START.date(), END)
        assert pending.status == "pending" and pending.members == () and pending.snapshot_id is None

    clock.at = t3
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert complete.status == "complete"
    assert complete.members == securities("000001", "000002", "000003")
    assert [security.name for security in complete.members] == ["新名", "补充名称", None]
    assert seen_observed[1] == (
        ObservedMember(Security("SZ", "000001"), t0),
        ObservedMember(Security("SZ", "000002"), t0),
    )
    assert [member.security.name for member in seen_observed[1]] == ["新名", None]
    assert [member.security.name for member in seen_observed[3]] == ["新名", "补充名称"]
    assert seen_observed[2] == seen_observed[1]
    assert seen_observed[3] == seen_observed[1]
    assert {member.first_seen_at for member in seen_observed[3]} == {t0}


def test_source_history_cache_store_persists_snapshots_and_progress_across_reopen_and_clears(tmp_path: Path) -> None:
    day = START.date()
    available = datetime.combine(day, time(14, 30), START.tzinfo)
    snap = CachedSourceSnapshot(
        plugin_id=PLUGIN_ID,
        strategy_id="gold_230",
        trading_date=day,
        snapshot_id="snap-gold-1",
        available_at=available,
        members=(Security("SH", "600519", "贵州茅台"), Security("SZ", "000001", "平安银行")),
    )
    progress = Publication(
        members=(ObservedMember(Security("SZ", "000001", "平安银行"), START),),
        received_at=START,
        next_read_at=START + timedelta(seconds=10),
        snapshot_id=None,
        cutoff=END,
        plugin_id=PLUGIN_ID,
    )
    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    try:
        assert store.get_snapshot(PLUGIN_ID, "gold_230", day) is None
        assert store.get_progress(PLUGIN_ID, "auction_alpha", day) is None
        store.put_snapshot(snap)
        store.save_progress(PLUGIN_ID, "auction_alpha", day, progress)
        assert store.get_snapshot(PLUGIN_ID, "gold_230", day) == snap
        assert store.get_progress(PLUGIN_ID, "auction_alpha", day) == progress
    finally:
        store.close()

    reopened = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    try:
        loaded = reopened.get_snapshot(PLUGIN_ID, "gold_230", day)
        assert loaded == snap
        assert loaded is not None and [s.name for s in loaded.members] == ["贵州茅台", "平安银行"]
        assert reopened.get_progress(PLUGIN_ID, "auction_alpha", day) == progress
        reopened.clear()
        assert reopened.get_snapshot(PLUGIN_ID, "gold_230", day) is None
        assert reopened.get_progress(PLUGIN_ID, "auction_alpha", day) is None
    finally:
        reopened.close()


@pytest.mark.parametrize("members", [(), securities("600519")])
def test_replay_hides_new_and_cached_complete_snapshots_until_available(setup, members: tuple[Security, ...]) -> None:
    clock, create = setup
    early = START - timedelta(seconds=1)
    calls = 0

    def read(*_args: object) -> SourceObservation:
        nonlocal calls
        calls += 1
        return SourceObservation("complete", members, received_at=early, available_at=START)

    source = create(read)
    deadline = clock.now() + timedelta(minutes=1)
    for _ in range(2):
        ephemeral = EphemeralPublications()
        before = source.candidates_at(PLUGIN_ID, "alpha", START.date(), early, deadline, ephemeral)
        assert before.status == "pending" and before.snapshot_id is None and before.members == ()
        assert before.next_check_at == START and before.problem is None
        at_release = source.candidates_at(PLUGIN_ID, "alpha", START.date(), START, deadline, ephemeral)
        assert at_release.status == "complete" and at_release.snapshot_id and at_release.members == members
        rewind = source.candidates_at(PLUGIN_ID, "alpha", START.date(), early, deadline, ephemeral)
        assert rewind == before
    assert calls == 1


def test_unified_channel_shares_known_response_across_live_trial_and_replay_with_as_of_gating(
    tmp_path: Path,
) -> None:
    day = START.date()
    release_at = datetime.combine(day, time(14, 30), START.tzinfo)
    clock = Clock()
    clock.at = release_at + timedelta(seconds=15)
    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    catalog = (SourceStrategy("gold_230", "黄金两点半", point_in_time=True),)
    try:
        replay_reader = FakeSourceReader(
            lambda *_: SourceObservation(
                "complete",
                members=securities("000001", "600519"),
                received_at=release_at,
                available_at=release_at,
            ),
            catalog=catalog,
        )
        first_service = SourcePublicationService(clock, replay_reader, plugin_id=PLUGIN_ID, store=store)
        try:
            first = first_service.candidates_at(
                PLUGIN_ID,
                "gold_230",
                day,
                release_at,
                clock.now() + timedelta(seconds=30),
                EphemeralPublications(),
            )
            assert first.status == "complete"
            assert first.members == securities("600519", "000001")
            assert first.snapshot_id is not None
            assert replay_reader.modes == ["replay"]
        finally:
            first_service.close()

        second_service = SourcePublicationService(
            clock,
            FakeSourceReader(lambda *_: pytest.fail("已知响应须由同一通道直接回答，不得再调插件"), catalog=catalog),
            plugin_id=PLUGIN_ID,
            store=store,
        )
        try:
            live = second_service.candidates(PLUGIN_ID, "gold_230", day, release_at + timedelta(minutes=5))
            assert live.status == "complete"
            assert live.snapshot_id == first.snapshot_id
            assert live.members == securities("600519", "000001")
            assert live.received_at == release_at

            trial = second_service.candidates_ephemeral(
                PLUGIN_ID, "gold_230", day, release_at + timedelta(minutes=5), EphemeralPublications()
            )
            assert trial.status == "complete"
            assert trial.snapshot_id == first.snapshot_id

            clock.at = datetime(2026, 12, 10, 16, 0, tzinfo=START.tzinfo)
            ephemeral = EphemeralPublications()
            deadline = clock.now() + timedelta(seconds=30)

            early = second_service.candidates_at(
                PLUGIN_ID, "gold_230", day, datetime.combine(day, time(9, 30), START.tzinfo), deadline, ephemeral
            )
            assert early.status == "pending"
            assert early.members == ()
            assert early.next_check_at == release_at
            assert early.snapshot_id is None

            still_early = second_service.candidates_at(
                PLUGIN_ID, "gold_230", day, datetime.combine(day, time(14, 29, 59), START.tzinfo), deadline, ephemeral
            )
            assert still_early.status == "pending"
            assert still_early.next_check_at == release_at

            at_release = second_service.candidates_at(PLUGIN_ID, "gold_230", day, release_at, deadline, ephemeral)
            assert at_release.status == "complete"
            assert at_release.snapshot_id == first.snapshot_id
            assert at_release.members == securities("600519", "000001")
            assert at_release.received_at == release_at
        finally:
            second_service.close()
    finally:
        store.close()


def test_batched_live_completion_archives_actual_available_at_and_non_pit_is_not_archived(tmp_path: Path) -> None:
    day = START.date()
    batch2_at = START + timedelta(seconds=10)
    clock = Clock()
    clock.at = START
    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    catalog = (
        SourceStrategy("batched", "分批策略", point_in_time=True),
        SourceStrategy("non_pit", "非时点目录", point_in_time=False),
    )
    batched_calls = 0

    def handler(
        strategy_id: str, _day: date, _deadline: datetime, _observed: tuple[ObservedMember, ...]
    ) -> SourceObservation:
        nonlocal batched_calls
        if strategy_id == "batched":
            batched_calls += 1
            if batched_calls == 1:
                return SourceObservation(
                    "pending",
                    members=securities("000001"),
                    received_at=clock.now(),
                    next_check_at=batch2_at,
                    cutoff=END,
                    replace=False,
                )
            return SourceObservation(
                "complete",
                members=securities("000002"),
                received_at=clock.now(),
                available_at=clock.now(),
                cutoff=END,
                replace=False,
            )
        return SourceObservation(
            "complete",
            members=securities("000001"),
            received_at=clock.now(),
            available_at=clock.now(),
        )

    service = SourcePublicationService(
        clock,
        FakeSourceReader(handler, catalog=catalog),
        plugin_id=PLUGIN_ID,
        store=store,
    )
    try:
        pending = service.candidates(PLUGIN_ID, "batched", day, END + timedelta(minutes=5))
        assert pending.status == "pending"
        assert store.get_snapshot(PLUGIN_ID, "batched", day) is None

        clock.at = batch2_at
        complete = service.candidates(PLUGIN_ID, "batched", day, END + timedelta(minutes=5))
        assert complete.status == "complete"
        cached_batched = store.get_snapshot(PLUGIN_ID, "batched", day)
        assert cached_batched is not None
        assert cached_batched.snapshot_id == complete.snapshot_id
        assert cached_batched.available_at == batch2_at
        assert cached_batched.members == securities("000001", "000002")

        clock.at = batch2_at + timedelta(seconds=10)
        live_reuse = service.candidates(PLUGIN_ID, "batched", day, END + timedelta(minutes=5))
        assert live_reuse.status == "complete"
        assert live_reuse.snapshot_id == complete.snapshot_id
        assert batched_calls == 2

        replay_before = service.candidates_at(
            PLUGIN_ID, "batched", day, START, clock.now() + timedelta(seconds=30), EphemeralPublications()
        )
        assert replay_before.status == "pending" and replay_before.next_check_at == batch2_at

        replay_ready = service.candidates_at(
            PLUGIN_ID, "batched", day, batch2_at, clock.now() + timedelta(seconds=30), EphemeralPublications()
        )
        assert replay_ready.status == "complete"
        assert replay_ready.snapshot_id == complete.snapshot_id
        assert replay_ready.members == securities("000001", "000002")
        assert batched_calls == 2

        non_pit = service.candidates_at(
            PLUGIN_ID,
            "non_pit",
            day,
            datetime.combine(day, time(10, 0), START.tzinfo),
            clock.now() + timedelta(seconds=30),
            EphemeralPublications(),
        )
        assert non_pit.status == "complete"
        assert store.get_snapshot(PLUGIN_ID, "non_pit", day) is None
    finally:
        service.close()
        store.close()


def test_corrupted_archived_snapshot_degrades_to_miss_and_repairs(tmp_path: Path) -> None:
    day = START.date()
    wrong_day_available = datetime.combine(day + timedelta(days=1), time(9, 25), START.tzinfo)
    clock = Clock()
    clock.at = END
    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    store.put_snapshot(
        CachedSourceSnapshot(
            plugin_id=PLUGIN_ID,
            strategy_id="alpha",
            trading_date=day,
            snapshot_id="bad-snap",
            available_at=wrong_day_available,
            members=securities("000001"),
        )
    )
    calls = 0

    def read(*_args: object) -> SourceObservation:
        nonlocal calls
        calls += 1
        return SourceObservation(
            "complete",
            members=securities("600519"),
            received_at=END,
            available_at=END,
        )

    service = SourcePublicationService(clock, FakeSourceReader(read), plugin_id=PLUGIN_ID, store=store)
    try:
        res = service.candidates_at(
            PLUGIN_ID, "alpha", day, END, clock.now() + timedelta(seconds=30), EphemeralPublications()
        )
        assert calls == 1
        assert res.status == "complete" and res.members == securities("600519")
        repaired = store.get_snapshot(PLUGIN_ID, "alpha", day)
        assert repaired is not None and repaired.available_at == END and repaired.members == securities("600519")
    finally:
        service.close()
        store.close()
