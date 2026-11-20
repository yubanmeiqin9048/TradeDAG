"""
新交易单元命令与查询；不以账户查询覆盖本地归属账本。
"""

from collections import defaultdict
from decimal import Decimal
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from contracts.common import Clock, Deadline
from contracts.errors import ContractViolation, RequestConflict
from contracts.trading_units import (
    AccountAssets,
    AccountAssetView,
    AccountReader,
    AccountUnavailable,
    AssignmentCommand,
    AssignmentPreview,
    CreateUnit,
    FeeRule,
    PositionLot,
    SaveFeeRule,
    TradingUnit,
    UnitLedger,
    UnitPage,
    UnitPosition,
    UpdateUnit,
)
from storage.trading_units import TradingUnitRepository
from storage.workbench import WorkbenchStore


class TradingUnitService:
    """
    管理 API 与后续规划共用单元服务，外部等待不进入写事务。
    """

    def __init__(self, store: WorkbenchStore, clock: Clock, account_reader: AccountReader | None = None) -> None:
        self.store, self.clock = store, clock
        self.account_reader = account_reader
        with store.transaction() as work:
            TradingUnitRepository(work.connection).initialize()
            work.commit()

    def create(self, command: CreateUnit) -> TradingUnit:
        """
        幂等创建零资产单元，重用身份且内容变化时拒绝。
        """
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            existing = repo.created(command.request_id)
            if existing:
                if existing[0] != command:
                    raise RequestConflict("新建请求身份已用于其他配置。")
                return existing[1]
            unit = TradingUnit(
                unit_id=uuid4(), revision=1, updated_at=self.clock.now(), **command.model_dump(exclude={"request_id"})
            )
            repo.save(unit)
            repo.record_creation(command, unit)
            work.commit()
            return unit

    def _account(self) -> AccountAssets:
        if self.account_reader is None:
            raise AccountUnavailable("尚未配置支持账户查询的终端；空库不表示账户为空。")
        started = self.clock.monotonic()
        account = self.account_reader.query_account(Deadline(started + 5))
        now = self.clock.now()
        day = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
        ages = (
            (now - account.started_at).total_seconds(),
            (now - account.completed_at).total_seconds(),
            (account.completed_at - account.started_at).total_seconds(),
            self.clock.monotonic() - started,
        )
        if (
            any(not 0 <= age <= 5 for age in ages)
            or account.trading_date != day
            or any(
                at.astimezone(ZoneInfo("Asia/Shanghai")).date() != day
                for at in (account.started_at, account.completed_at)
            )
        ):
            raise AccountUnavailable("账户证据超过五秒、跨日或时间无效，请重新查询。")
        keys = [item.key for item in account.positions]
        if len(set(keys)) != len(keys) or any(item.sellable_quantity > item.quantity for item in account.positions):
            raise AccountUnavailable("账户持仓重复或可卖数量无效。")
        return account

    def _assets(self, repo: TradingUnitRepository, account: AccountAssets) -> AccountAssetView:
        issues = []
        if repo.state()[1] not in (None, account.account_id):
            issues.append("账户身份与本地账本不符，须核对。")
        cash = account.available_cash - sum((unit.cash for unit in repo.list_units()), Decimal("0.00"))
        if cash < 0:
            issues.append("账户现金低于已归属现金，须核对；不会覆盖单元账本。")
        assigned: dict[tuple[str, str], int] = defaultdict(int)
        for lot in repo.lots():
            assigned[lot.key] += lot.quantity
        remaining = []
        for item in account.positions:
            quantity = item.quantity - assigned.pop(item.key, 0)
            if quantity < 0:
                issues.append(f"{item.market}:{item.code} 账户数量低于已归属数量，须核对。")
            elif quantity:
                # 账户可卖量不能推断归属，显示剩余份额的保守可卖下界。
                remaining.append(
                    item.model_copy(
                        update={
                            "quantity": quantity,
                            "sellable_quantity": max(0, item.sellable_quantity - (item.quantity - quantity)),
                        }
                    )
                )
        if any(assigned.values()):
            issues.append("账户缺少本地已归属持仓，须核对。")
        if account.unsettled_orders:
            issues.append("账户存在未决委托，冻结归属未核清前不能分配资产。")
        if repo.reservations():
            issues.append("本地存在未决原单预占，核对完成前不能分配资产。")
        return AccountAssetView(account=account, unallocated_cash=cash, unallocated_positions=remaining, issues=issues)

    def account_assets(self) -> AccountAssetView:
        """
        外部查询在事务外完成；返回账户事实和未分配余额，不自动分摊差异。
        """
        account = self._account()
        with self.store.transaction() as work:
            return self._assets(TradingUnitRepository(work.connection), account)

    def ledger(self, unit_id: UUID) -> UnitLedger:
        """
        返回本单元批次和含费成本，同股跨单元保持独立身份。
        """
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            unit = repo.get(unit_id)
            if unit is None:
                raise KeyError(unit_id)
            groups: dict[tuple[str, str], list[PositionLot]] = defaultdict(list)
            for lot in repo.lots(unit_id):
                groups[lot.key].append(lot)
            positions = []
            for key, lots in sorted(groups.items()):
                lots.sort(key=lambda item: (item.acquired_on, str(item.lot_id)))
                quantity = sum(item.quantity for item in lots)
                amount = sum((item.cost_amount for item in lots), Decimal("0.00"))
                positions.append(
                    UnitPosition(
                        position_id=uuid5(unit_id, ":".join(key)),
                        unit_id=unit_id,
                        market=lots[0].market,
                        code=lots[0].code,
                        quantity=quantity,
                        cost_amount=amount,
                        cost_price=amount / quantity,
                        acquired_on=lots[0].acquired_on,
                        lots=lots,
                    )
                )
            reservations = repo.reservations(unit_id)
            occupied = set(groups) | {item.key for item in reservations if item.side == "buy"}
            reserved_cash = sum((item.cash for item in reservations), Decimal("0.00"))
            return UnitLedger(
                unit=unit,
                positions=positions,
                reservations=reservations,
                reserved_cash=reserved_cash,
                occupied_slots=len(occupied),
                pending_items=self._pending(repo, unit),
            )

    @staticmethod
    def _pending(repo: TradingUnitRepository, unit: TradingUnit) -> list[str]:
        return (
            (["存在归属现金"] if unit.cash else [])
            + (["存在归属持仓"] if repo.lots(unit.unit_id) else [])
            + (["存在未决原单预占"] if repo.reservations(unit.unit_id) else [])
            + (["存在有效工作流引用"] if repo.references(unit.unit_id) else [])
        )

    def delete(self, unit_id: UUID) -> None:
        """
        仅无资产、未决原单及有效引用时可直接删除；其他情况应归档。
        """
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            unit = repo.get(unit_id)
            if unit is None:
                raise KeyError(unit_id)
            pending = self._pending(repo, unit)
            if pending:
                raise RequestConflict("不能删除：" + "；".join(pending))
            repo.delete(unit_id)
            work.commit()

    def _validate_assignment(
        self, repo: TradingUnitRepository, command: AssignmentCommand, account: AccountAssets
    ) -> TradingUnit:
        unit = repo.get(command.unit_id)
        if unit is None:
            raise KeyError(command.unit_id)
        if unit.archived:
            raise RequestConflict("单元已归档，不能新增资产归属。")
        assets = self._assets(repo, account)
        if assets.issues:
            raise RequestConflict("；".join(assets.issues))
        if command.cash == 0 and not command.lots:
            raise ContractViolation("须选择现金或持仓才能预览。", fields=("cash", "lots"))
        if command.cash > assets.unallocated_cash:
            raise RequestConflict("未分配现金不足，不能借用其他单元资产。")
        remaining = {item.key: item.quantity for item in assets.unallocated_positions}
        for lot in command.lots:
            remaining[lot.key] = remaining.get(lot.key, 0) - lot.quantity
            if remaining[lot.key] < 0 or lot.acquired_on > account.trading_date:
                raise RequestConflict("未分配持仓不足或取得日期晚于账户日期。")
        return unit

    def preview_assignment(self, command: AssignmentCommand) -> AssignmentPreview:
        """
        固定账户和本地资源版本；重试返回原预览，不延长或改写依据。
        """
        with self.store.transaction() as work:
            existing = TradingUnitRepository(work.connection).preview(command.request_id, by_request=True)
            if existing:
                if existing.command != command:
                    raise RequestConflict("预览请求身份已用于其他归属内容。")
                return existing
        account = self._account()
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            existing = repo.preview(command.request_id, by_request=True)
            if existing:
                if existing.command != command:
                    raise RequestConflict("预览请求身份已用于其他归属内容。")
                return existing
            self._validate_assignment(repo, command, account)
            preview = AssignmentPreview(
                preview_id=uuid4(), command=command, account=account, ledger_revision=repo.state()[0]
            )
            repo.save_preview(preview)
            work.commit()
            return preview

    def confirm_assignment(self, preview_id: UUID) -> AssignmentPreview:
        """
        重查账户和本地占用，差异拒绝；账本、批次、确认回执在同一短事务提交。
        """
        with self.store.transaction() as work:
            preview = TradingUnitRepository(work.connection).preview(preview_id)
            if preview is None:
                raise KeyError(preview_id)
            if preview.confirmed:
                return preview
        account = self._account()
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            preview = repo.preview(preview_id)
            assert preview is not None
            if preview.confirmed:
                return preview
            excluded = {"started_at", "completed_at"}
            if (
                preview.account.model_dump(exclude=excluded) != account.model_dump(exclude=excluded)
                or repo.state()[0] != preview.ledger_revision
            ):
                raise RequestConflict("账户快照或本地占用已变化，请重新预览。")
            unit = self._validate_assignment(repo, preview.command, account)
            repo.bind_account(account.account_id)
            repo.save(
                unit.model_copy(
                    update={
                        "cash": (unit.cash + preview.command.cash).quantize(Decimal("0.01")),
                        "updated_at": self.clock.now(),
                    }
                )
            )
            for lot in preview.command.lots:
                repo.save_lot(
                    PositionLot(lot_id=uuid4(), unit_id=unit.unit_id, assignment_id=preview_id, **lot.model_dump())
                )
            preview = preview.model_copy(update={"confirmed": True})
            repo.save_preview(preview)
            work.commit()
            return preview

    def get(self, unit_id: UUID) -> TradingUnit:
        """
        返回最新单元；不存在时抛出 KeyError。
        """
        with self.store.transaction() as work:
            unit = TradingUnitRepository(work.connection).get(unit_id)
            if unit is None:
                raise KeyError(unit_id)
            return unit

    def list(self, offset: int = 0, limit: int = 50) -> UnitPage:
        """
        返回单元分页、总数及查询时间。
        """
        with self.store.transaction() as work:
            units = TradingUnitRepository(work.connection).list_units()
            return UnitPage(items=units[offset : offset + limit], total=len(units), updated_at=self.clock.now())

    def update(self, unit_id: UUID, command: UpdateUnit) -> TradingUnit:
        """
        配置采用乐观并发校验，保存不改变资产归属。
        """
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            unit = repo.get(unit_id)
            if unit is None:
                raise KeyError(unit_id)
            if unit.revision != command.expected_revision:
                raise RequestConflict("单元配置已变化，请重新载入。")
            unit = unit.model_copy(
                update={
                    **command.model_dump(exclude={"expected_revision"}, exclude_none=True),
                    "revision": unit.revision + 1,
                    "updated_at": self.clock.now(),
                }
            )
            repo.save(unit)
            work.commit()
            return unit

    def fee_rule(self) -> FeeRule | None:
        """
        返回账户当前费用规则；未配置显式返回 None，不假设券商费率。
        """
        with self.store.transaction() as work:
            return TradingUnitRepository(work.connection).fee_rule()

    def save_fee_rule(self, command: SaveFeeRule) -> FeeRule:
        """
        校验设置修订后保存新规则，原规则供旧计划继续引用。
        """
        with self.store.transaction() as work:
            repo = TradingUnitRepository(work.connection)
            previous = repo.fee_rule()
            revision = previous.revision if previous else 0
            if revision != command.expected_revision:
                raise RequestConflict("费用设置已变化，请重新载入。")
            rule = FeeRule(
                rule_id=uuid4(),
                revision=revision + 1,
                updated_at=self.clock.now(),
                **command.model_dump(exclude={"expected_revision"}),
            )
            repo.save_fee_rule(rule)
            work.commit()
            return rule
