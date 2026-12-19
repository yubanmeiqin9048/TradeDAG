"""
账户快照、核对结果、滚动资源推算基准、活动覆盖进度、已见活动证据与采集阻断的集中存储定义及类型化访问接口。

其中活动覆盖状态（wb_collection：连续活动覆盖起点与水位日期）与滚动资源推算基准（wb_account_baseline：
资源推算所依据的快照、账本余额与在途预占）保持独立建模，互不混用。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Literal, cast

from pydantic import TypeAdapter

from contracts.common import Security
from contracts.ledger import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountSnapshot,
    ExternalFill,
    Reservation,
)
from contracts.runtime import ReadTx, WriteTx

from ._codec import canonical_json
from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn, _write_conn

type BlockerScopeKind = Literal["all", "cash", "holdings", "security"]

_ACCOUNT_SNAPSHOT = TypeAdapter(AccountSnapshot)
_ACCOUNT_RECONCILIATION = TypeAdapter(AccountReconciliation)
_ACCOUNT_BASELINE = TypeAdapter(AccountBaseline)
_ACCOUNT_HOLDINGS = TypeAdapter(tuple[AccountHolding, ...])
_RESERVATIONS = TypeAdapter(tuple[Reservation, ...])
_EXTERNAL_FILL = TypeAdapter(ExternalFill)


def _issue_row(issue: AccountResourceIssue) -> tuple[str, str, str, str | None, str]:
    market = issue.security.market if issue.security is not None else ""
    code = issue.security.code if issue.security is not None else ""
    return issue.scope, market, code, issue.security.name if issue.security else None, issue.reason


@dataclass(frozen=True)
class AccountBaselineRecord:
    """
    滚动资源推算基准及其关联的实测账户快照、建立基准时的账本总现金、持仓与在途预占。
    """

    baseline: AccountBaseline
    snapshot: AccountSnapshot
    cash_at_read: Decimal
    holdings_at_read: tuple[AccountHolding, ...]
    reservations_at_read: tuple[Reservation, ...]


@dataclass(frozen=True)
class CollectionCoverage:
    """
    账户活动连续覆盖状态；与滚动资源推算基准分别表达，记录首次活动覆盖起点、已覆盖交易日水位、最近核对时间与当前限制原因。
    """

    baseline_at: datetime | None
    covered_through: date | None
    checked_at: datetime | None
    reason: str | None


def install_account_tables(conn: Connection) -> None:
    """
    在初始化事务内创建账户核对模块独占的 6 张持久化表。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    for ddl in (
        "CREATE TABLE wb_account (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)",
        """CREATE TABLE wb_account_baseline (id INTEGER PRIMARY KEY CHECK(id=1),
            body TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES wb_account(id),
            cash TEXT NOT NULL, holdings TEXT NOT NULL, reservations TEXT NOT NULL)""",
        "CREATE TABLE wb_collection(id INTEGER PRIMARY KEY CHECK(id=1), baseline TEXT, covered TEXT, checked TEXT, reason TEXT)",
        "CREATE TABLE wb_reconciliation(id INTEGER PRIMARY KEY CHECK(id=1), result TEXT NOT NULL)",
        "CREATE TABLE wb_activity_seen(id TEXT PRIMARY KEY, evidence TEXT NOT NULL)",
        "CREATE TABLE wb_collection_blocker(scope TEXT, market TEXT, code TEXT, name TEXT, reason TEXT, PRIMARY KEY(scope,market,code))",
    ):
        conn.execute(ddl)


ACCOUNT_SCHEMA = SchemaComponent(
    name="account",
    tables=(
        "wb_account",
        "wb_account_baseline",
        "wb_collection",
        "wb_reconciliation",
        "wb_activity_seen",
        "wb_collection_blocker",
    ),
    indexes=(),
    install=install_account_tables,
    change_rules=(
        ChangeRule("wb_account", ("snapshot",), ("account",)),
        ChangeRule(
            "wb_account_baseline",
            ("body", "snapshot_id", "cash", "holdings", "reservations"),
            ("account",),
        ),
        ChangeRule("wb_collection", ("baseline", "covered", "checked", "reason"), ("account", "status")),
        ChangeRule("wb_reconciliation", ("result",), ("account", "status")),
        ChangeRule("wb_collection_blocker", ("scope", "market", "code", "name", "reason"), ("account", "status")),
    ),
)


class AccountStore:
    """
    账户快照、核对结果、推算基准、活动覆盖进度与采集阻断的类型化存储接口；不向业务层暴露表名、SQL 或底层连接。
    """

    def latest_account(self, tx: ReadTx) -> AccountSnapshot | None:
        """
        读取最近保存的终端实测账户快照；尚未采集时返回 None。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :return: 最近的 AccountSnapshot，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT snapshot FROM wb_account ORDER BY rowid DESC LIMIT 1").fetchone()
        return _ACCOUNT_SNAPSHOT.validate_json(row[0]) if row is not None else None

    def get_account(self, tx: ReadTx, snapshot_id: str) -> AccountSnapshot | None:
        """
        按快照身份读取已保存的账户快照。

        :param tx: 调用方提供的活动事务句柄。
        :param snapshot_id: 账户快照稳定身份。
        :return: 对应的 AccountSnapshot，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT snapshot FROM wb_account WHERE id=?", (snapshot_id,)).fetchone()
        return _ACCOUNT_SNAPSHOT.validate_json(row[0]) if row is not None else None

    def insert_account(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        """
        写入一条新的终端实测账户快照记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param snapshot: 已通过终端边界与版本校验的账户快照。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_account VALUES(?,?)",
            (snapshot.account_snapshot_id, canonical_json(snapshot, adapter=_ACCOUNT_SNAPSHOT)),
        )

    def get_baseline(self, tx: ReadTx) -> AccountBaselineRecord | None:
        """
        读取当前滚动资源推算基准及其关联的实测快照、基准账本总现金、持仓与在途预占。

        :param tx: 调用方提供的活动事务句柄。
        :return: AccountBaselineRecord，尚未建立基准时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                """SELECT body,snapshot,cash,holdings,reservations
                   FROM wb_account_baseline JOIN wb_account ON wb_account.id=snapshot_id"""
            )
            .fetchone()
        )
        if row is None:
            return None
        return AccountBaselineRecord(
            baseline=_ACCOUNT_BASELINE.validate_json(row[0]),
            snapshot=_ACCOUNT_SNAPSHOT.validate_json(row[1]),
            cash_at_read=Decimal(row[2]),
            holdings_at_read=_ACCOUNT_HOLDINGS.validate_json(row[3]),
            reservations_at_read=_RESERVATIONS.validate_json(row[4]),
        )

    def baseline_snapshot_id(self, tx: ReadTx) -> str | None:
        """
        读取当前滚动资源推算基准绑定的实测快照身份。

        :param tx: 调用方提供的活动事务句柄。
        :return: 快照身份字符串；未建立基准时返回 None。
        """
        row = _read_conn(tx).execute("SELECT snapshot_id FROM wb_account_baseline WHERE id=1").fetchone()
        return row[0] if row is not None else None

    def save_baseline(
        self,
        tx: WriteTx,
        baseline: AccountBaseline,
        cash: Decimal,
        holdings: tuple[AccountHolding, ...],
        reservations: tuple[Reservation, ...],
    ) -> None:
        """
        保存或滚动更新账户推算基准及建立该基准时的账本总现金、持仓与活动预占。

        :param tx: 调用方提供的活动写事务句柄。
        :param baseline: 本轮成功核对确立的账户基准元数据。
        :param cash: 建立基准时账本现金总额（元）。
        :param holdings: 建立基准时账本逐股持仓元组。
        :param reservations: 建立基准时仍处于活动状态的在途预占元组。
        """
        _write_conn(tx).execute(
            """INSERT INTO wb_account_baseline VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               body=excluded.body,snapshot_id=excluded.snapshot_id,cash=excluded.cash,
               holdings=excluded.holdings,reservations=excluded.reservations""",
            (
                canonical_json(baseline, adapter=_ACCOUNT_BASELINE),
                baseline.account_snapshot_id,
                str(cash),
                canonical_json(holdings, adapter=_ACCOUNT_HOLDINGS),
                canonical_json(reservations, adapter=_RESERVATIONS),
            ),
        )

    def latest_reconciliation(self, tx: ReadTx) -> AccountReconciliation | None:
        """
        读取最近保存的一次完整核对结果（含失败或部分核验结果）。

        :param tx: 调用方提供的活动事务句柄。
        :return: 最近的 AccountReconciliation，未执行过核对时返回 None。
        """
        row = _read_conn(tx).execute("SELECT result FROM wb_reconciliation WHERE id=1").fetchone()
        return _ACCOUNT_RECONCILIATION.validate_json(row[0]) if row is not None else None

    def save_reconciliation(self, tx: WriteTx, result: AccountReconciliation) -> None:
        """
        保存或覆盖最近一次完整核对结果；结果完全相同时不触发无意义变更通知。

        :param tx: 调用方提供的活动写事务句柄。
        :param result: 本轮完整核对结果。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_reconciliation VALUES(1,?) ON CONFLICT(id) DO UPDATE SET result=excluded.result",
            (canonical_json(result, adapter=_ACCOUNT_RECONCILIATION),),
        )

    def list_blockers(self, tx: ReadTx) -> tuple[AccountResourceIssue, ...]:
        """
        按稳定顺序（scope、market、code）读取当前全部采集阻断范围。

        :param tx: 调用方提供的活动事务句柄。
        :return: 有序的 AccountResourceIssue 元组。
        """
        return tuple(
            AccountResourceIssue(
                cast(BlockerScopeKind, scope),
                Security(market, code, name) if scope == "security" else None,
                reason,
            )
            for scope, market, code, name, reason in _read_conn(tx).execute(
                "SELECT scope,market,code,name,reason FROM wb_collection_blocker ORDER BY scope,market,code"
            )
        )

    def list_blocker_reasons(self, tx: ReadTx) -> tuple[str, ...]:
        """
        按字典序返回当前全部去重后的采集阻断原因说明。

        :param tx: 调用方提供的活动事务句柄。
        :return: 去重且有序的中文原因元组。
        """
        return tuple(
            row[0]
            for row in _read_conn(tx).execute("SELECT DISTINCT reason FROM wb_collection_blocker ORDER BY reason")
        )

    def upsert_blocker(self, tx: WriteTx, issue: AccountResourceIssue) -> None:
        """
        写入或替换单条采集阻断记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param issue: 阻断范围与中文原因。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_collection_blocker VALUES(?,?,?,?,?) "
            "ON CONFLICT(scope,market,code) DO UPDATE SET name=excluded.name,reason=excluded.reason",
            _issue_row(issue),
        )

    def insert_blocker_if_absent(self, tx: WriteTx, issue: AccountResourceIssue) -> bool:
        """
        仅在同范围尚无阻断时写入新阻断，保留同范围原有的核对阻断说明。

        :param tx: 调用方提供的活动写事务句柄。
        :param issue: 待写入的阻断范围与中文原因。
        :return: 实际新增了阻断记录返回 True，同范围已存在阻断返回 False。
        """
        cursor = _write_conn(tx).execute(
            "INSERT OR IGNORE INTO wb_collection_blocker VALUES(?,?,?,?,?)",
            _issue_row(issue),
        )
        return cursor.rowcount > 0

    def upsert_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        """
        批量写入或替换多条采集阻断记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param issues: 待写入或更新的阻断记录序列。
        """
        if not issues:
            return
        _write_conn(tx).executemany(
            "INSERT INTO wb_collection_blocker VALUES(?,?,?,?,?) "
            "ON CONFLICT(scope,market,code) DO UPDATE SET name=excluded.name,reason=excluded.reason",
            (_issue_row(issue) for issue in issues),
        )

    def replace_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        """
        整表替换为本轮完整核对得到的采集阻断集合；内容完全一致时不执行写操作，避免虚假变更通知。

        :param tx: 调用方提供的活动写事务句柄。
        :param issues: 本轮核对后生效的阻断集合。
        """
        conn = _write_conn(tx)
        incoming = [_issue_row(issue) for issue in issues]
        existing = set(conn.execute("SELECT scope,market,code,name,reason FROM wb_collection_blocker"))
        if len(incoming) == len(existing) and set(incoming) == existing:
            return
        conn.execute("DELETE FROM wb_collection_blocker")
        if incoming:
            conn.executemany("INSERT INTO wb_collection_blocker VALUES(?,?,?,?,?)", incoming)

    def delete_blockers_by_scope(self, tx: WriteTx, scope: BlockerScopeKind) -> None:
        """
        清除指定范围类别（如 cash）的采集阻断记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param scope: 待清除的阻断范围类别。
        """
        _write_conn(tx).execute("DELETE FROM wb_collection_blocker WHERE scope=?", (scope,))

    def delete_all_blockers_with_reason_prefix(self, tx: WriteTx, prefix: str) -> None:
        """
        仅清除全局范围中原因以指定前缀开头的临时跟踪读取失败阻断。

        :param tx: 调用方提供的活动写事务句柄。
        :param prefix: 临时读取失败原因前缀。
        """
        _write_conn(tx).execute(
            "DELETE FROM wb_collection_blocker WHERE scope='all' AND reason LIKE ?",
            (f"{prefix}%",),
        )

    def get_coverage(self, tx: ReadTx) -> CollectionCoverage:
        """
        读取账户活动覆盖进度记录；尚未记录时返回全空字段的 CollectionCoverage。

        :param tx: 调用方提供的活动事务句柄。
        :return: 当前活动覆盖起点、覆盖水位日、最近核对时间及限制原因。
        """
        row = _read_conn(tx).execute("SELECT baseline,covered,checked,reason FROM wb_collection WHERE id=1").fetchone()
        if row is None:
            return CollectionCoverage(None, None, None, None)
        return CollectionCoverage(
            baseline_at=datetime.fromisoformat(row[0]) if row[0] else None,
            covered_through=date.fromisoformat(row[1]) if row[1] else None,
            checked_at=datetime.fromisoformat(row[2]) if row[2] else None,
            reason=row[3],
        )

    def mark_restart_pending(self, tx: WriteTx, reason: str) -> None:
        """
        重启恢复时清除上次采集核对时间并标记等待连续补采原因，保留已有活动覆盖起点与水位日。

        :param tx: 调用方提供的活动写事务句柄。
        :param reason: 重启后的状态说明。
        """
        _write_conn(tx).execute("UPDATE wb_collection SET checked=NULL,reason=? WHERE id=1", (reason,))

    def save_coverage(
        self,
        tx: WriteTx,
        *,
        baseline_at: datetime,
        covered_through: date,
        checked_at: datetime,
    ) -> None:
        """
        推进连续活动覆盖进度并清空限制原因；活动覆盖起点与滚动推算基准互不覆盖。

        :param tx: 调用方提供的活动写事务句柄。
        :param baseline_at: 账户活动首次连续覆盖的起点时间。
        :param covered_through: 本次已连续覆盖到的北京时间交易日（含当天）。
        :param checked_at: 本轮核对完成时间。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_collection VALUES(1,?,?,?,NULL) "
            "ON CONFLICT(id) DO UPDATE SET baseline=excluded.baseline,"
            "covered=excluded.covered,checked=excluded.checked,reason=NULL",
            (baseline_at.isoformat(), covered_through.isoformat(), checked_at.isoformat()),
        )

    def record_collection_reason(self, tx: WriteTx, reason: str) -> None:
        """
        记录采集或核对失败原因；尚无覆盖记录时插入仅含原因的行，已有行则只更新原因不回退水位。

        :param tx: 调用方提供的活动写事务句柄。
        :param reason: 脱敏后的中文失败原因。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_collection(id,reason) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET reason=excluded.reason",
            (reason,),
        )

    def update_checked_at(self, tx: WriteTx, checked_at: datetime) -> None:
        """
        在已有覆盖记录上更新最近一次观测或核对时间，不改变活动覆盖起点与水位日。

        :param tx: 调用方提供的活动写事务句柄。
        :param checked_at: 最近观测或核对时间。
        """
        _write_conn(tx).execute("UPDATE wb_collection SET checked=? WHERE id=1", (checked_at.isoformat(),))

    def update_reason(self, tx: WriteTx, reason: str) -> None:
        """
        在已有覆盖记录上更新当前限制原因。

        :param tx: 调用方提供的活动写事务句柄。
        :param reason: 当前生效的脱敏限制原因。
        """
        _write_conn(tx).execute("UPDATE wb_collection SET reason=? WHERE id=1", (reason,))

    def has_seen_activity(self, tx: ReadTx, identity: str) -> bool:
        """
        判断指定外部成交活动身份是否已被活动覆盖过程记录。

        :param tx: 调用方提供的活动事务句柄。
        :param identity: 外部成交稳定去重身份。
        :return: 已记录返回 True，否则返回 False。
        """
        return _read_conn(tx).execute("SELECT 1 FROM wb_activity_seen WHERE id=?", (identity,)).fetchone() is not None

    def get_seen_activity(self, tx: ReadTx, identity: str) -> ExternalFill | None:
        """
        按外部成交身份读取已记录的活动证据，用于校验历史成交是否出现矛盾事实。

        :param tx: 调用方提供的活动事务句柄。
        :param identity: 外部成交稳定去重身份。
        :return: 已记录的 ExternalFill，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT evidence FROM wb_activity_seen WHERE id=?", (identity,)).fetchone()
        return _EXTERNAL_FILL.validate_json(row[0]) if row is not None else None

    def record_seen_activities(self, tx: WriteTx, items: Sequence[tuple[str, ExternalFill]]) -> None:
        """
        批量幂等写入本轮活动覆盖已观测到的成交证据，已存在的相同身份保持不变。

        :param tx: 调用方提供的活动写事务句柄。
        :param items: (外部成交身份, ExternalFill) 元组序列。
        """
        if not items:
            return
        _write_conn(tx).executemany(
            "INSERT OR IGNORE INTO wb_activity_seen VALUES(?,?)",
            ((identity, _EXTERNAL_FILL.dump_json(fill).decode()) for identity, fill in items),
        )
