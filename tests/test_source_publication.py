"""
用实际宿主来源发布服务、内存替身读取和隔离 SQLite 验证共享发布进度，不依赖任何具体外部来源协议。
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from threading import Event, Thread
from typing import cast

import pytest

from contracts.common import Problem, Rejected, Security
from contracts.data import Strategy, StrategyGroup
from market import source_store
from market.source_reader import ObservedMember, SourceObservation, SourceStrategy
from market.source_service import MultiSourceService, SourcePluginEntry, SourcePublicationService
from storage.database import WorkbenchDatabase
from tests.memory_uow import MemoryUnitOfWork
from tests.test_strategy_catalog import END, START, Clock

PLUGIN_ID = "fake_src"

STRATEGIES = (
    SourceStrategy("alpha", "策略甲"),
    SourceStrategy("beta", "策略乙"),
)


class FakeSourceReader:
    """
    内存选股来源读取替身，按测试回调返回单次原始观测。
    """

    def __init__(
        self,
        handler: Callable[[str, date, datetime, tuple[ObservedMember, ...]], SourceObservation],
        *,
        catalog: tuple[SourceStrategy, ...] = STRATEGIES,
    ) -> None:
        self._handler = handler
        self._catalog = catalog

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return self._catalog

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        return self._handler(strategy_id, trading_date, deadline, observed)


def securities(*codes: str) -> tuple[Security, ...]:
    return tuple(Security("SH" if code.startswith(("6", "9")) else "SZ", code) for code in codes)


def names_for(*codes: str, label: str = "样本") -> dict[Security, str]:
    return {sec: label for sec in securities(*codes)}


@pytest.fixture
def setup():
    clock = Clock()
    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
    services = []

    def create(handler, *, plugin_id=PLUGIN_ID, context="ctx-default", catalog=STRATEGIES):
        service = SourcePublicationService(
            clock,
            db,
            FakeSourceReader(handler, catalog=catalog),
            plugin_id=plugin_id,
            context=context,
        )
        services.append(service)
        return service

    yield clock, create
    for service in services:
        service.close()
    db.close()


@pytest.fixture
def disk_setup(tmp_path):
    clock = Clock()
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db", source_store.create_tables), synchronous="OFF")
    services = []

    def create(handler, *, plugin_id=PLUGIN_ID, context="ctx-default", catalog=STRATEGIES, reopen=False):
        service = SourcePublicationService(
            clock,
            replace(WorkbenchDatabase.open(db.directory), synchronous="OFF") if reopen else db,
            FakeSourceReader(handler, catalog=catalog),
            plugin_id=plugin_id,
            context=context,
        )
        services.append(service)
        return service

    yield clock, create
    for service in services:
        service.close()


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
                names=names_for(*first),
                received_at=clock.now(),
                next_check_at=clock.now() + timedelta(seconds=10),
                cutoff=END,
            )
        if step == 2:
            return SourceObservation(
                "pending",
                members=securities(*first),
                names=names_for(*first, label="新名"),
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
        return SourceObservation(
            "complete",
            members=securities(*extra),
            names=names_for(*extra),
            received_at=clock.now(),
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
    assert complete.status == "ready" and complete.problem is None and complete.snapshot_id
    assert complete.members == securities(*(first + extra))
    assert complete.names[Security("SZ", "000001")] == "新名"
    assert complete.names[Security("SZ", "000007")] == "样本"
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
        SourceObservation("complete", members=(), received_at=END + timedelta(seconds=20)),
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
    assert complete.status == "ready" and complete.members == () and complete.snapshot_id is not None
    assert complete.problem is None and source.observation == (END + timedelta(seconds=20), True)


def test_partial_progress_and_completed_snapshot_survive_reopen_for_late_consumers(disk_setup):
    clock, create = disk_setup
    first = create(
        lambda *_: SourceObservation(
            "pending",
            members=securities("000001"),
            names=names_for("000001"),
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
        return SourceObservation(
            "complete",
            members=securities("000002"),
            names=names_for("000002"),
            received_at=clock.now(),
            cutoff=END,
        )

    second = create(second_read, reopen=True)
    complete = second.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert captured_observed == [(ObservedMember(Security("SZ", "000001"), START, "样本"),)]
    assert complete.status == "ready" and complete.members == securities("000001", "000002")
    second.close()

    clock.at += timedelta(seconds=40)
    late = create(lambda *_: pytest.fail("完整共享快照不应重新请求"), reopen=True)
    cached = late.candidates(PLUGIN_ID, "alpha", START.date(), END)
    assert cached == complete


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
                names=names_for("000001", "000002"),
                received_at=clock.now(),
                next_check_at=END,
                cutoff=END,
            )
        return SourceObservation(
            "complete",
            members=(),
            received_at=clock.now(),
            replace=True,
        )

    source = create(read)
    partial = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert partial.status == "pending" and partial.members == () and partial.deadline == END
    clock.at = END
    with pytest.raises(Rejected) as expired:
        source.candidates(PLUGIN_ID, "alpha", START.date(), partial.deadline)
    assert expired.value.problem.code == "timeout" and len(calls) == 1
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    assert complete.status == "ready" and complete.members == () and len(calls) == 2


def test_late_response_is_not_added_to_shared_progress(disk_setup):
    clock, create = disk_setup
    calls = []

    def late_read(_strategy, _day, _deadline, _observed):
        calls.append(clock.at)
        clock.at = END
        return SourceObservation(
            "pending",
            members=securities("000001", "000002"),
            names=names_for("000001", "000002"),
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
        return SourceObservation(
            "complete",
            members=securities("000003"),
            names=names_for("000003"),
            received_at=clock.now(),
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
        return SourceObservation(
            "complete",
            members=securities("000001"),
            names=names_for("000001"),
            received_at=clock.now(),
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
    assert complete.status == "ready" and len(calls) == 1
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
        return SourceObservation(
            "complete",
            members=securities("000001"),
            names=names_for("000001"),
            received_at=clock.now(),
        )

    source = create(read)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(source.candidates, PLUGIN_ID, "beta", START.date(), deadline)
        try:
            assert entered.wait(2)
            deferred = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
            assert deferred.status == "pending" and deferred.members == () and deferred.snapshot_id is None
            assert deferred.deadline == deadline and deferred.next_check_at == END + timedelta(milliseconds=100)
            assert calls == ["beta"]
        finally:
            release.set()
        waiting = first.result(timeout=2)

    assert waiting.status == "pending" and waiting.next_check_at == END + timedelta(seconds=10)
    clock.at = deferred.next_check_at
    complete = source.candidates(PLUGIN_ID, "alpha", START.date(), deadline)
    assert complete.status == "ready" and complete.members == (Security("SZ", "000001"),)
    assert complete.deadline == deadline and complete.snapshot_id
    assert source.candidates(PLUGIN_ID, "beta", START.date(), deadline) == waiting
    assert calls == ["beta", "alpha"]


@pytest.mark.parametrize("change", ["plugin", "context", "day", "strategy"])
def test_different_source_contexts_do_not_reuse_complete_snapshot(setup, change):
    clock, create = setup
    clock.at = END
    source = create(
        lambda *_: SourceObservation(
            "complete",
            members=securities("000001"),
            names=names_for("000001"),
            received_at=clock.now(),
        )
    )
    first = source.candidates(PLUGIN_ID, "alpha", START.date(), END + timedelta(minutes=1))
    calls = []

    def second_read(strategy_id, trading_date, _deadline, _observed):
        calls.append((strategy_id, trading_date))
        return SourceObservation(
            "complete",
            members=securities("000002"),
            names=names_for("000002"),
            received_at=clock.now(),
        )

    if change == "day":
        clock.at += timedelta(days=1)
    other_plugin = "other_src" if change == "plugin" else PLUGIN_ID
    other = create(
        second_read,
        plugin_id=other_plugin,
        context="ctx-other" if change == "context" else "ctx-default",
    )
    result = other.candidates(
        other_plugin,
        "beta" if change == "strategy" else "alpha",
        clock.at.date(),
        clock.at + timedelta(minutes=1),
    )
    assert result.status == "ready" and result.members == (Security("SZ", "000002"),)
    assert result.snapshot_id != first.snapshot_id and len(calls) == 1


def test_multi_source_service_separates_identical_strategies_records_plugin_id_and_fails_on_missing() -> None:
    from contracts.data import StrategyGroup
    from market.source_reader import SourceStrategy
    from market.source_service import MultiSourceService, SourcePluginEntry

    clock = Clock()
    clock.at = END
    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
    try:
        dup_catalog = (SourceStrategy("top10", "精选十股"),)
        reader_a = FakeSourceReader(
            lambda *_: SourceObservation("complete", members=securities("000001"), received_at=clock.now()),
            catalog=dup_catalog,
        )
        reader_b = FakeSourceReader(
            lambda *_: SourceObservation("complete", members=securities("000002"), received_at=clock.now()),
            catalog=dup_catalog,
        )
        multi = MultiSourceService(
            clock,
            db,
            (
                SourcePluginEntry("plugin_a", "来源甲", reader=reader_a, config_digest="digest-same"),
                SourcePluginEntry("plugin_b", "来源乙", reader=reader_b, config_digest="digest-same"),
                SourcePluginEntry("plugin_broken", "故障来源", reader=None, config_digest=None, reason="插件启动失败"),
            ),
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

            with db.read() as tx:
                pub_a = source_store.read(tx, ("plugin_a", "digest-same", START.date().isoformat(), "top10"))
                pub_b = source_store.read(tx, ("plugin_b", "digest-same", START.date().isoformat(), "top10"))
            assert pub_a is not None and pub_a.plugin_id == "plugin_a"
            assert pub_b is not None and pub_b.plugin_id == "plugin_b"

            with pytest.raises(Rejected) as unavailable:
                multi.candidates("plugin_broken", "top10", START.date(), END + timedelta(minutes=1))
            assert unavailable.value.problem.code == "read_failed"
            assert "插件启动失败" in unavailable.value.problem.message

            with pytest.raises(Rejected) as missing:
                multi.candidates("plugin_missing", "top10", START.date(), END + timedelta(minutes=1))
            assert missing.value.problem.code == "read_failed"
        finally:
            multi.close()
    finally:
        db.close()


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
    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
    multi = MultiSourceService(
        clock,
        db,
        (
            SourcePluginEntry("broken", "故障来源", BrokenCatalog(unexpected_read), "broken"),
            SourcePluginEntry(
                "valid",
                "正常来源",
                FakeSourceReader(unexpected_read, catalog=(SourceStrategy(" alpha ", ""),)),
                "valid",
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
        db.close()


def test_source_reader_system_exit_completes_future_and_allows_prompt_close() -> None:
    clock = Clock()
    clock.at = END

    def exiting_read(
        _strategy: str, _day: date, _deadline: datetime, _observed: tuple[ObservedMember, ...]
    ) -> SourceObservation:
        raise SystemExit("CANARY_SOURCE_SYSTEM_EXIT")

    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
    source = SourcePublicationService(clock, db, FakeSourceReader(exiting_read), plugin_id=PLUGIN_ID, context="test")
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
        db.close()
    assert closed.is_set()
