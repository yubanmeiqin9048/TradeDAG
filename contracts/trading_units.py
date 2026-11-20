"""
独立交易单元的账本合同；金额为元，数量为股，不引用旧股池模型。
"""

from datetime import date
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from contracts.common import Deadline


class LedgerModel(BaseModel):
    """
    拒绝未知字段并固定查询值，修改通过业务命令完成。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class CreateUnit(LedgerModel):
    """
    新建单元只配置归属，不自动取得账户资产。
    """

    request_id: UUID = Field(description="新建请求稳定身份，重试复用")
    name: str = Field(min_length=1, max_length=100, description="单元名称")
    max_holdings: int = Field(ge=1, le=10000, description="最大持股数，同单元同股只占一位")
    allocation_mode: Literal["remaining_slots", "batch_equal"] = Field(description="按剩余名额分配或本批等权")


class UpdateUnit(LedgerModel):
    """
    单元配置单独修订，不随工作流修订冻结。
    """

    expected_revision: int = Field(ge=1, description="读取时的单元修订")
    name: str | None = Field(default=None, min_length=1, max_length=100, description="新的单元名称")
    max_holdings: int | None = Field(default=None, ge=1, le=10000, description="新的最大持股数")
    allocation_mode: Literal["remaining_slots", "batch_equal"] | None = Field(default=None, description="新的分配方式")
    archived: bool | None = Field(default=None, description="是否归档；归档保留账本和待处理事项")


class TradingUnit(LedgerModel):
    """
    单元配置与实时账本余额；初始现金为零，浮盈不增加现金。
    """

    unit_id: UUID = Field(description="独立单元稳定身份")
    revision: int = Field(ge=1, description="单元配置修订")
    name: str = Field(description="单元名称")
    max_holdings: int = Field(ge=1, description="最大持股数")
    allocation_mode: Literal["remaining_slots", "batch_equal"] = Field(description="新买目标含费现金分配方式")
    archived: bool = Field(default=False, description="归档后不能新增资产归属")
    cash: Decimal = Field(default=Decimal("0.00"), ge=0, description="单元现金，元")
    updated_at: AwareDatetime = Field(description="最近配置或账本变化时刻")


class UnitPage(LedgerModel):
    """
    单元展示分页，不限制业务资源查询。
    """

    items: list[TradingUnit] = Field(description="本页单元")
    total: int = Field(description="单元总数")
    updated_at: AwareDatetime = Field(description="本次查询时刻")


class UnitSecurity(LedgerModel):
    """
    首版仅接受沪深普通 A 股，身份不包含名称或报价。
    """

    market: Literal["SH", "SZ"] = Field(description="证券市场")
    code: str = Field(pattern=r"^\d{6}$", description="六位证券代码，保留前导零")

    @model_validator(mode="after")
    def ordinary_a_share(self) -> "UnitSecurity":
        """
        排除基金、债券、B 股及存托凭证代码范围。
        """
        prefixes = (
            ("600", "601", "603", "605", "688") if self.market == "SH" else ("000", "001", "002", "003", "300", "301")
        )
        if not self.code.startswith(prefixes):
            raise ValueError("仅支持沪深普通 A 股。")
        return self

    @property
    def key(self) -> tuple[str, str]:
        """
        返回跨合同比较使用的完整证券身份。
        """
        return self.market, self.code


class AccountHolding(UnitSecurity):
    """
    账户实际数量，不推导单元归属或成本。
    """

    quantity: int = Field(ge=0, description="账户总股数")
    sellable_quantity: int = Field(ge=0, description="终端报告的账户可卖股数")


class AccountAssets(LedgerModel):
    """
    本次账户证据；没有完整资金、持仓和未决委托覆盖时不可分配。
    """

    account_id: str = Field(min_length=1, description="完整账户身份，不以尾号匹配")
    trading_date: date = Field(description="终端明确的当前交易日期")
    started_at: AwareDatetime = Field(description="本次查询开始时刻")
    completed_at: AwareDatetime = Field(description="本次查询完成时刻")
    available_cash: Decimal = Field(ge=0, allow_inf_nan=False, description="券商可用现金，元，已扣券商冻结")
    positions: tuple[AccountHolding, ...] = Field(description="本次完整持仓，不使用旧快照补齐")
    unsettled_orders: bool = Field(description="当前是否存在未终结或状态未知的原单")


class AccountUnavailable(ValueError):
    """
    账户事实不可用，不将失败的空集合显示为空账户。
    """


@runtime_checkable
class AccountReader(Protocol):
    """
    新业务显式账户查询边界；只读账户，不发送委托。
    """

    def query_account(self, deadline: Deadline) -> AccountAssets:
        """
        返回新鲜完整证据，否则抛出 AccountUnavailable；不得回退缓存。
        """
        ...


class AssignmentLot(UnitSecurity):
    """
    已有资产的可核对取得批次；成本由使用者依据记录声明，非伪造成交。
    """

    quantity: int = Field(gt=0, description="本批归属股数")
    acquired_on: date = Field(description="原买入成交日期，持有交易日数从次日计算")
    cost_amount: Decimal = Field(gt=0, max_digits=20, decimal_places=2, description="剩余含买费成本总额，元")
    basis: str = Field(min_length=1, max_length=500, description="成本和取得日期的核对依据")


class PositionLot(AssignmentLot):
    """
    持久化的归属批次，稳定身份随重开保留。
    """

    lot_id: UUID = Field(description="持仓批次身份")
    unit_id: UUID = Field(description="原交易单元身份")
    assignment_id: UUID = Field(description="资产确认依据身份")


class UnitPosition(UnitSecurity):
    """
    同单元同股汇总，成本不由卖出收入摊低。
    """

    position_id: UUID = Field(description="由单元与完整证券身份确定的稳定持仓身份")
    unit_id: UUID = Field(description="原交易单元")
    quantity: int = Field(description="剩余股数")
    cost_amount: Decimal = Field(description="剩余含买费成本总额，元")
    cost_price: Decimal = Field(description="含买费加权每股成本，元/股，不做分舍入")
    acquired_on: date = Field(description="最早仍有剩余份额的批次日期")
    lots: list[PositionLot] = Field(description="按取得日期、稳定身份排序的剩余批次")


class UnitReservation(UnitSecurity):
    """
    在途原单占用；待确认计划不写入，撤单请求本身不释放。
    """

    order_id: UUID = Field(description="预占所属的稳定原单身份")
    unit_id: UUID = Field(description="资源所属单元")
    side: Literal["buy", "sell"] = Field(description="买入占现金，卖出占股数")
    cash: Decimal = Field(ge=0, max_digits=20, decimal_places=2, description="剩余含费资金预占，元；卖出为零")
    quantity: int = Field(ge=0, description="剩余在途股数；买入占同股名额，卖出限制可卖数量")

    @model_validator(mode="after")
    def validate_side(self) -> "UnitReservation":
        """
        卖出不占现金，释放后应删除占用记录。
        """
        if self.side == "sell" and self.cash != 0:
            raise ValueError("卖出预占不能包含现金。")
        return self


class UnitLedger(LedgerModel):
    """
    单元最新资源查询，不随工作流修订冻结。
    """

    unit: TradingUnit = Field(description="单元配置和实际现金")
    positions: list[UnitPosition] = Field(description="单元归属持仓")
    reservations: list[UnitReservation] = Field(description="各原单剩余资金或数量占用")
    reserved_cash: Decimal = Field(description="本地买入资金预占，元")
    occupied_slots: int = Field(description="持仓和在途买单的同股去重名额")
    pending_items: list[str] = Field(description="归档后仍需处理的资产、原单或引用")


class AssignmentCommand(LedgerModel):
    """
    仅增量归属未分配资产；每份持仓须有成本和日期依据。
    """

    request_id: UUID = Field(description="预览稳定请求身份")
    unit_id: UUID = Field(description="目标单元")
    cash: Decimal = Field(ge=0, max_digits=20, decimal_places=2, description="归属现金，元")
    lots: list[AssignmentLot] = Field(default_factory=list, description="新增归属批次")


class AssignmentPreview(LedgerModel):
    """
    固定预览依据，确认重验；已确认预览不可重复增加账本。
    """

    preview_id: UUID = Field(description="预览及确认的幂等身份")
    command: AssignmentCommand = Field(description="待确认归属内容")
    account: AccountAssets = Field(description="预览时完整账户事实")
    ledger_revision: int = Field(description="预览时本地账本变化序号")
    confirmed: bool = Field(default=False, description="是否已经原子完成归属")


class AccountAssetView(LedgerModel):
    """
    显示真实账户与未分配资产；差异阻止分配，不改写单元账本。
    """

    account: AccountAssets = Field(description="本次真实账户证据")
    unallocated_cash: Decimal = Field(description="尚未归属现金，元；负值表示账户差异")
    unallocated_positions: list[AccountHolding] = Field(description="尚未归属的账户持仓")
    issues: list[str] = Field(description="阻止分配的账户差异或未决占用")


class FeeParameters(LedgerModel):
    """
    账户配置的规则计费，不代表券商对账费用；费率使用小数比例。
    """

    commission_rate: Decimal = Field(ge=0, le=1, description="佣金费率，例如 0.0003 表示万分之三")
    minimum_commission: Decimal = Field(
        ge=0, max_digits=20, decimal_places=2, description="每原单最低佣金，元；零成交不计"
    )
    transfer_rate_sh: Decimal = Field(ge=0, le=1, description="沪市双向过户费率，小数比例")
    transfer_rate_sz: Decimal = Field(ge=0, le=1, description="深市双向过户费率，小数比例")
    buy_tax_rate: Decimal = Field(ge=0, le=1, description="买入适用税费率，小数比例")
    sell_tax_rate: Decimal = Field(ge=0, le=1, description="卖出适用税费率，小数比例")


class SaveFeeRule(FeeParameters):
    """
    修改仅影响后续固定计划，已固定规则保持不变。
    """

    expected_revision: int = Field(ge=0, description="当前设置修订；尚未配置时为零")


class FeeRule(FeeParameters):
    """
    可由计划/原单固定引用的不可变规则快照。
    """

    rule_id: UUID = Field(description="规则快照稳定身份")
    revision: int = Field(ge=1, description="账户费用设置修订")
    updated_at: AwareDatetime = Field(description="该规则保存时刻")


class FeeAmounts(LedgerModel):
    """
    同原单累计金额计算，各项 ROUND_HALF_UP 舍入到分后相加。
    """

    commission: Decimal = Field(description="累计佣金，元")
    transfer_fee: Decimal = Field(description="累计过户费，元")
    tax: Decimal = Field(description="累计适用税费，元")
    total: Decimal = Field(description="累计规则费用合计，元；新增成交只记累计差额")
