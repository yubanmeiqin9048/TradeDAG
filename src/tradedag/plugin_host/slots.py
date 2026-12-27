from __future__ import annotations

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from threading import Lock, RLock
from typing import Any, Protocol

from tradedag.kernel.types import Problem, Rejected

from .manager import PluginGenerationHandle, PluginManager, PluginSwitchPlan

type Observation = tuple[datetime, bool]


@dataclass(frozen=True)
class SlotResourceHooks[T]:
    """
    宿主围绕插件能力实例构建包装资源时向代次租约登记的排空、在途查询与撤销回调集合。
    """

    drain: Callable[[T], None] | None = None
    has_in_flight: Callable[[T], bool] | None = None
    revoke: Callable[[T], None] | None = None


@dataclass(frozen=True)
class TradeSwitchGuard[T]:
    """
    在途交易切换保护策略：在热切换终端类能力前暂停新调用并确认无在途下单或撤单。
    """

    begin_switch: Callable[[T, float], bool]
    resume_new_calls: Callable[[T], None]
    has_in_flight_trade: Callable[[T], bool]
    wait_seconds: float = 1.0


@dataclass(frozen=True)
class SingleSwapResult[T]:
    """
    单选能力槽位执行一次热切换检查后的结果快照。
    """

    changed: bool
    previous: T
    current: T
    previous_plugin_id: str | None
    current_plugin_id: str | None
    acquire: Callable[[], Callable[[], None]] | None
    revoke_previous: bool


@dataclass(frozen=True)
class MultiSlotEntry[EntryT]:
    """
    多选能力槽位中单个已选用插件的激活或不可用条目。
    """

    plugin_id: str
    plugin_name: str
    generation_id: int | None
    config_digest: str | None
    capability: Any | None
    entry: EntryT | None
    reason: str | None = None


@dataclass(frozen=True)
class MultiSwapResult[EntryT, SnapshotT]:
    """
    多选能力槽位执行一次热切换检查后的聚合快照与租约释放回调集合。
    """

    changed: bool
    order: tuple[str, ...]
    snapshot: SnapshotT
    releases: tuple[Callable[[], None], ...]
    revoked_entries: tuple[EntryT, ...]


class CapabilitySlot(Protocol):
    """
    受 `CapabilitySlotCoordinator` 统一编排的能力槽位公共协议。
    """

    @property
    def capability_id(self) -> str: ...

    @property
    def observation(self) -> Observation | None: ...

    def prepare_switch(self, plan: PluginSwitchPlan) -> None: ...

    def abort_switch(self, plan: PluginSwitchPlan) -> None: ...

    def apply_switch(self, plan: PluginSwitchPlan) -> Any: ...


class SingleCapabilitySlot[T]:
    """
    单选插件能力（如 `market`、`terminal`）的通用热切换与代次租约槽位。

    统一封装 `(plugin_id, generation_id)` 变更检测、锁内原子切换、代次资源钩子注册、
    租约固定、外部观测上报以及可选的在途交易切换保护。
    """

    def __init__(
        self,
        manager: PluginManager,
        capability_id: str,
        *,
        build: Callable[[str, Any, PluginGenerationHandle | None], T],
        build_empty: Callable[[], T],
        resource_hooks: SlotResourceHooks[T] | None = None,
        trade_guard: TradeSwitchGuard[T] | None = None,
        observation_getter: Callable[[T], Observation | None] | None = None,
        on_swap: Callable[[SingleSwapResult[T]], None] | None = None,
        switch_lock: Lock | RLock | None = None,
    ) -> None:
        self._manager = manager
        self._capability_id = capability_id
        self._build = build
        self._build_empty = build_empty
        self._resource_hooks = resource_hooks
        self._trade_guard = trade_guard
        self._observation_getter = observation_getter
        self._on_swap = on_swap
        self.switch_lock: Lock | RLock = switch_lock if switch_lock is not None else RLock()
        self._state_lock = Lock()
        self._observation: Observation | None = None
        self._paused: list[T] = []
        self._revoked_with_trade: T | None = None

        initial, acquire, key = self._build_current()
        self._current: T = initial
        self._acquire: Callable[[], Callable[[], None]] | None = acquire
        self._active_key: tuple[str | None, int | None] = key

    @property
    def capability_id(self) -> str:
        """
        返回本槽位绑定的能力标识。
        """
        return self._capability_id

    @property
    def active_key(self) -> tuple[str | None, int | None]:
        """
        返回当前槽位激活的 `(plugin_id, generation_id)` 标识。
        """
        with self._state_lock:
            return self._active_key

    @property
    def current(self) -> T:
        """
        返回当前已激活的能力包装或服务实例。
        """
        with self._state_lock:
            return self._current

    @property
    def acquire_fn(self) -> Callable[[], Callable[[], None]] | None:
        """
        返回当前激活代次的租约申请回调；未绑定插件代次时为 None。
        """
        with self._state_lock:
            return self._acquire

    @property
    def observation(self) -> Observation | None:
        """
        返回最近一次外部读取观测 `(时刻, 是否成功)`；优先读取当前包装的实时观测。
        """
        with self._state_lock:
            current = self._current
            recorded = self._observation
        if self._observation_getter is not None:
            live = self._observation_getter(current)
            if live is not None:
                return live
        return recorded

    def record_observation(self, checked_at: datetime, ok: bool) -> None:
        """
        显式记录一次外部观测结果。
        """
        with self._state_lock:
            self._observation = (checked_at, ok)

    @contextmanager
    def lease(self) -> Generator[T]:
        """
        在固定当前代次租约的前提下借用当前能力实例，退出上下文后自动释放租约。
        """
        with self._state_lock:
            current = self._current
            acquire = self._acquire
        release = acquire() if acquire is not None else None
        try:
            yield current
        finally:
            if release is not None:
                release()

    def _register_hooks(self, generation: PluginGenerationHandle | None, instance: T) -> None:
        if generation is None or self._resource_hooks is None or instance is None:
            return
        hooks = self._resource_hooks
        generation.add_resource_hooks(
            drain=(lambda inst=instance, fn=hooks.drain: fn(inst)) if hooks.drain is not None else None,
            has_in_flight=(
                (lambda inst=instance, fn=hooks.has_in_flight: fn(inst)) if hooks.has_in_flight is not None else None
            ),
            revoke=(lambda inst=instance, fn=hooks.revoke: fn(inst)) if hooks.revoke is not None else None,
        )

    def _build_current(self) -> tuple[T, Callable[[], Callable[[], None]] | None, tuple[str | None, int | None]]:
        entry = self._manager.single_capability_entry(self._capability_id)
        if entry is None:
            return self._build_empty(), None, (None, None)
        plugin_id, capability = entry
        generation = self._manager.active_generation(plugin_id)
        instance = self._build(plugin_id, capability, generation)
        if instance is None:
            return instance, None, (None, None)
        self._register_hooks(generation, instance)
        if generation is not None:
            return instance, generation.acquire, (plugin_id, generation.generation_id)
        return instance, None, (plugin_id, None)

    def _affects_slot(self, plan: PluginSwitchPlan) -> bool:
        with self._state_lock:
            prev_plugin_id = self._active_key[0]
        return (
            self._capability_id in plan.attached_capabilities
            or self._capability_id in plan.removed_capabilities
            or (prev_plugin_id is not None and prev_plugin_id in plan.replaced_plugins)
            or (prev_plugin_id is not None and prev_plugin_id in plan.revoked_plugins)
        )

    def prepare_switch(self, plan: PluginSwitchPlan) -> None:
        """
        在插件管理器提交热切换前执行在途交易保护；若存在未完成下单或撤单则拒绝切换。
        """
        if self._trade_guard is None or not self._affects_slot(plan):
            return
        with self._state_lock:
            revoked = self._revoked_with_trade
            current = self._current
        if revoked is not None:
            if self._trade_guard.has_in_flight_trade(revoked):
                raise Rejected(Problem("blocked", "原终端仍有未完成的下单或撤单调用，请等待原调用结束后重试"))
            with self._state_lock:
                if self._revoked_with_trade is revoked:
                    self._revoked_with_trade = None
        if current is None:
            return
        if not self._trade_guard.begin_switch(current, self._trade_guard.wait_seconds):
            raise Rejected(Problem("blocked", "终端仍有未完成的下单或撤单调用，暂不能切换，请等待原调用结束后重试"))
        with self._state_lock:
            self._paused.append(current)

    def abort_switch(self, plan: PluginSwitchPlan) -> None:
        """
        切换中止时恢复被暂停接收新调用的原能力实例。
        """
        if self._trade_guard is None or not self._affects_slot(plan):
            return
        with self._state_lock:
            to_resume = list(self._paused)
            self._paused.clear()
        for item in to_resume:
            self._trade_guard.resume_new_calls(item)

    def apply_switch(self, plan: PluginSwitchPlan) -> SingleSwapResult[T]:
        """
        在插件切换完成后按需重建并原子替换当前槽位实例，同时触发可选的 `on_swap` 回调。
        """
        with self.switch_lock:
            entry = self._manager.single_capability_entry(self._capability_id)
            next_plugin_id = entry[0] if entry is not None else None
            next_gen = self._manager.active_generation(next_plugin_id) if next_plugin_id is not None else None
            next_key = (next_plugin_id, next_gen.generation_id if next_gen is not None else None)
            with self._state_lock:
                prev_key = self._active_key
                previous = self._current
                prev_acquire = self._acquire
            should_swap = (
                self._capability_id in plan.attached_capabilities
                or self._capability_id in plan.removed_capabilities
                or next_key != prev_key
            )
            if not should_swap:
                return SingleSwapResult(
                    changed=False,
                    previous=previous,
                    current=previous,
                    previous_plugin_id=prev_key[0],
                    current_plugin_id=prev_key[0],
                    acquire=prev_acquire,
                    revoke_previous=False,
                )

            revoked = frozenset(plan.revoked_plugins)
            revoke_previous = prev_key[0] is not None and prev_key[0] in revoked
            next_instance, next_acquire, resolved_key = self._build_current()
            with self._state_lock:
                self._paused.clear()
                self._current = next_instance
                self._acquire = next_acquire
                self._active_key = resolved_key
                if (
                    self._trade_guard is not None
                    and previous is not None
                    and self._trade_guard.has_in_flight_trade(previous)
                ):
                    self._revoked_with_trade = previous
            result = SingleSwapResult(
                changed=True,
                previous=previous,
                current=next_instance,
                previous_plugin_id=prev_key[0],
                current_plugin_id=resolved_key[0],
                acquire=next_acquire,
                revoke_previous=revoke_previous,
            )
            if self._on_swap is not None:
                self._on_swap(result)
            return result


class MultiCapabilitySlot[EntryT, SnapshotT]:
    """
    多选插件能力（如 `sources`）的通用热切换、按代次复用与聚合快照槽位。

    自动按选择顺序重建多插件条目，复用未变更且未撤销的 `(plugin_id, generation_id)` 包装，
    注册代次资源钩子并集中管理租约释放。
    """

    def __init__(
        self,
        manager: PluginManager,
        capability_id: str,
        *,
        build_entry: Callable[[str, str, Any, PluginGenerationHandle], EntryT],
        build_snapshot: Callable[[tuple[MultiSlotEntry[EntryT], ...], Mapping[str, EntryT]], SnapshotT],
        resource_hooks: SlotResourceHooks[EntryT] | None = None,
        unavailable_reason: str = "插件不可用",
        observation_getter: Callable[[SnapshotT], Observation | None] | None = None,
        on_swap: Callable[[MultiSwapResult[EntryT, SnapshotT]], None] | None = None,
        switch_lock: Lock | RLock | None = None,
    ) -> None:
        self._manager = manager
        self._capability_id = capability_id
        self._build_entry = build_entry
        self._build_snapshot = build_snapshot
        self._resource_hooks = resource_hooks
        self._unavailable_reason = unavailable_reason
        self._observation_getter = observation_getter
        self._on_swap = on_swap
        self.switch_lock: Lock | RLock = switch_lock if switch_lock is not None else RLock()
        self._state_lock = Lock()
        self._active_entries: dict[str, tuple[int, EntryT]] = {}
        self._active_order: tuple[str, ...] = ()
        self._observation: Observation | None = None

        initial = self._rebuild(revoked_ids=frozenset())
        self._snapshot: SnapshotT = initial.snapshot
        self._initial_releases: tuple[Callable[[], None], ...] = initial.releases

    @property
    def capability_id(self) -> str:
        """
        返回本槽位绑定的能力标识。
        """
        return self._capability_id

    @property
    def current(self) -> SnapshotT:
        """
        返回当前生效的多插件聚合快照。
        """
        with self._state_lock:
            return self._snapshot

    @property
    def active_order(self) -> tuple[str, ...]:
        """
        返回当前生效的有序插件标识元组。
        """
        with self._state_lock:
            return self._active_order

    @property
    def initial_releases(self) -> tuple[Callable[[], None], ...]:
        """
        返回首次装配时为当前聚合快照申请的代次租约释放回调元组。
        """
        return self._initial_releases

    @property
    def observation(self) -> Observation | None:
        """
        返回最近一次外部读取观测 `(时刻, 是否成功)`。
        """
        with self._state_lock:
            snapshot = self._snapshot
            recorded = self._observation
        if self._observation_getter is not None:
            live = self._observation_getter(snapshot)
            if live is not None:
                return live
        return recorded

    def record_observation(self, checked_at: datetime, ok: bool) -> None:
        """
        显式记录一次外部观测结果。
        """
        with self._state_lock:
            self._observation = (checked_at, ok)

    def _register_entry_hooks(self, generation: PluginGenerationHandle, entry: EntryT) -> None:
        if self._resource_hooks is None:
            return
        hooks = self._resource_hooks
        generation.add_resource_hooks(
            drain=(lambda item=entry, fn=hooks.drain: fn(item)) if hooks.drain is not None else None,
            has_in_flight=(
                (lambda item=entry, fn=hooks.has_in_flight: fn(item)) if hooks.has_in_flight is not None else None
            ),
            revoke=(lambda item=entry, fn=hooks.revoke: fn(item)) if hooks.revoke is not None else None,
        )

    def _rebuild(self, *, revoked_ids: frozenset[str]) -> MultiSwapResult[EntryT, SnapshotT]:
        selected = self._manager.active_selection(self._capability_id)
        selected_ids = selected if isinstance(selected, tuple) else ()
        with self._state_lock:
            previous_by_plugin = dict(self._active_entries)
            next_by_plugin: dict[str, tuple[int, EntryT]] = {}
            reused_entries: dict[str, EntryT] = {}
            slot_entries: list[MultiSlotEntry[EntryT]] = []
            releases: list[Callable[[], None]] = []
            revoked_entries: list[EntryT] = []

            for plugin_id in selected_ids:
                record = self._manager.record(plugin_id)
                plugin_name = record.name if record is not None else plugin_id
                generation = self._manager.active_generation(plugin_id)
                capability = generation.capability(self._capability_id) if generation is not None else None
                if generation is not None and capability is not None:
                    previous = previous_by_plugin.get(plugin_id)
                    if (
                        previous is not None
                        and previous[0] == generation.generation_id
                        and plugin_id not in revoked_ids
                    ):
                        entry_obj = previous[1]
                    else:
                        entry_obj = self._build_entry(plugin_id, plugin_name, capability, generation)
                        self._register_entry_hooks(generation, entry_obj)
                    reused_entries[plugin_id] = entry_obj
                    next_by_plugin[plugin_id] = (generation.generation_id, entry_obj)
                    releases.append(generation.acquire())
                    slot_entries.append(
                        MultiSlotEntry(
                            plugin_id=plugin_id,
                            plugin_name=plugin_name,
                            generation_id=generation.generation_id,
                            config_digest=generation.config_digest,
                            capability=capability,
                            entry=entry_obj,
                            reason=None,
                        )
                    )
                    continue

                cap_status = record.capabilities.get(self._capability_id) if record is not None else None
                reason = (
                    (cap_status.reason if cap_status is not None and cap_status.reason else None)
                    or (record.reason if record is not None and record.reason else None)
                    or self._unavailable_reason
                )
                slot_entries.append(
                    MultiSlotEntry(
                        plugin_id=plugin_id,
                        plugin_name=plugin_name,
                        generation_id=None,
                        config_digest=None,
                        capability=None,
                        entry=None,
                        reason=reason,
                    )
                )

            for plugin_id in revoked_ids:
                previous = previous_by_plugin.get(plugin_id)
                if previous is not None:
                    revoked_entries.append(previous[1])

            self._active_entries = next_by_plugin
            self._active_order = selected_ids

        snapshot = self._build_snapshot(tuple(slot_entries), reused_entries)
        with self._state_lock:
            self._snapshot = snapshot
        return MultiSwapResult(
            changed=True,
            order=selected_ids,
            snapshot=snapshot,
            releases=tuple(releases),
            revoked_entries=tuple(revoked_entries),
        )

    def prepare_switch(self, plan: PluginSwitchPlan) -> None:
        """
        多选能力默认无阻塞前置校验。
        """
        _ = plan

    def abort_switch(self, plan: PluginSwitchPlan) -> None:
        """
        多选能力默认无需中止恢复动作。
        """
        _ = plan

    def apply_switch(self, plan: PluginSwitchPlan) -> MultiSwapResult[EntryT, SnapshotT]:
        """
        在插件切换完成后按需重建多选能力快照并通知 `on_swap`。
        """
        with self.switch_lock:
            revoked = frozenset(plan.revoked_plugins)
            selected = self._manager.active_selection(self._capability_id)
            selected_ids = selected if isinstance(selected, tuple) else ()
            with self._state_lock:
                current_order = self._active_order
                current_snapshot = self._snapshot
            should_swap = (
                self._capability_id in plan.attached_capabilities
                or self._capability_id in plan.removed_capabilities
                or bool(revoked)
                or selected_ids != current_order
            )
            if not should_swap:
                return MultiSwapResult(
                    changed=False,
                    order=current_order,
                    snapshot=current_snapshot,
                    releases=(),
                    revoked_entries=(),
                )
            result = self._rebuild(revoked_ids=revoked)
            if self._on_swap is not None:
                self._on_swap(result)
            return result


class CapabilitySlotCoordinator:
    """
    将多个能力槽位统一挂载到 `PluginManager` 的热切换生命周期钩子上，并提供统一的能力观测查询入口。
    """

    def __init__(
        self,
        manager: PluginManager,
        slots: Sequence[CapabilitySlot],
        *,
        shared_lock: Lock | RLock | None = None,
    ) -> None:
        self._manager = manager
        self._slots = tuple(slots)
        self._by_id: dict[str, CapabilitySlot] = {slot.capability_id: slot for slot in self._slots}
        self._shared_lock = shared_lock
        self._manager.set_switch_hooks(
            before_switch=self.before_switch,
            on_switch=self.on_switch,
            on_switch_abort=self.on_switch_abort,
        )

    def before_switch(self, plan: PluginSwitchPlan) -> None:
        """
        按注册顺序对全部槽位执行切换前保护；若后序槽位拒绝切换，自动回滚已暂停的前序槽位。
        """
        prepared: list[CapabilitySlot] = []
        try:
            for slot in self._slots:
                slot.prepare_switch(plan)
                prepared.append(slot)
        except BaseException:
            for slot in reversed(prepared):
                slot.abort_switch(plan)
            raise

    def on_switch_abort(self, plan: PluginSwitchPlan) -> None:
        """
        切换中止时按逆序恢复所有槽位的暂停状态。
        """
        for slot in reversed(self._slots):
            slot.abort_switch(plan)

    def on_switch(self, plan: PluginSwitchPlan) -> None:
        """
        按注册顺序应用全部槽位的热切换变更。
        """
        if self._shared_lock is not None:
            with self._shared_lock:
                for slot in self._slots:
                    slot.apply_switch(plan)
            return
        for slot in self._slots:
            slot.apply_switch(plan)

    def observation(self, capability_id: str) -> Observation | None:
        """
        返回指定能力的最近外部观测结果；未注册或尚无观测时返回 None。
        """
        slot = self._by_id.get(capability_id)
        return slot.observation if slot is not None else None


__all__ = [
    "CapabilitySlot",
    "CapabilitySlotCoordinator",
    "MultiCapabilitySlot",
    "MultiSlotEntry",
    "MultiSwapResult",
    "Observation",
    "SingleCapabilitySlot",
    "SingleSwapResult",
    "SlotResourceHooks",
    "TradeSwitchGuard",
]
