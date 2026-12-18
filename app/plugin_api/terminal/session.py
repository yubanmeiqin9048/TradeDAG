"""
宿主统一串行调用、总期限、迟到回报与排空关闭；超时不中断原生驱动，关闭不直接关闭插件容器。
"""

from collections.abc import Callable
from concurrent.futures import Future
from datetime import date
from threading import Lock, Thread

from contracts.diagnostics import logger

from ..plugin import Clock
from .capability import TerminalCapability
from .context import AccountIdentityError, BeforeSendError, CommandContext
from .models import (
    ActivityEvidence,
    ExternalOrderReference,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    SendStatus,
    TerminalCall,
)


class ManagedSession:
    """
    包装一个终端能力对象；超时仍持有操作槽直到原生调用完成，不自动重发。

    `close()` 仅撤销新许可并排空在途调用，底层插件实例的关闭由插件管理器统一调用一次。
    """

    def __init__(self, adapter: TerminalCapability, clock: Clock) -> None:
        self.adapter, self.clock = adapter, clock
        self.account_id = adapter.account_id
        self._slot = Lock()
        self._late_lock = Lock()
        self._late: dict[str, SendEvidence] = {}
        self._closed = False

    def _call[T](
        self, call: TerminalCall, work: Callable[[CommandContext], T], *, late: Callable[[T], None] | None = None
    ) -> T:
        ctx = CommandContext(call, self.clock, lambda: not self._closed)
        budget = ctx.remaining()
        if budget <= 0 or not self._slot.acquire(timeout=budget):
            raise BeforeSendError("终端等待已到期，未跨发送点")
        result: Future[T] = Future()

        def run() -> None:
            try:
                ctx.check()
                result.set_result(work(ctx))
            except BeforeSendError as exc:
                logger.warning(
                    "terminal.stopped",
                    request_id=call.request_id,
                    status="possibly_sent" if ctx.dispatched else "not_sent",
                )
                try:
                    if isinstance(exc, AccountIdentityError) and call.identity_failed is not None:
                        call.identity_failed()
                except (Exception, SystemExit) as failure:  # noqa: BLE001  将核验失败的保存错误交回宿主。
                    logger.exception("terminal.identity_record_failed", request_id=call.request_id)
                    result.set_exception(
                        RuntimeError("终端核验失败记录异常退出") if isinstance(failure, SystemExit) else failure
                    )
                else:
                    result.set_exception(TimeoutError("跨过发送点后不能证明未发") if ctx.dispatched else exc)
            except (Exception, SystemExit) as exc:  # noqa: BLE001  驱动异常或 SystemExit 须交回调用者，不能丢失发送点认知或令等待方挂死。
                logger.exception(
                    "terminal.failed",
                    request_id=call.request_id,
                    phase="after_dispatch" if ctx.dispatched else "before_dispatch",
                )
                result.set_exception(RuntimeError("终端驱动异常退出") if isinstance(exc, SystemExit) else exc)
            finally:
                if not result.done():
                    result.set_exception(RuntimeError("终端驱动未返回结果"))
                self._slot.release()

        Thread(target=logger.wrap(run), name="terminal-call", daemon=True).start()
        try:
            return result.result(timeout=ctx.remaining())
        except TimeoutError:
            if late is not None:

                def collect(done: Future[T]) -> None:
                    if done.exception() is None:
                        late(done.result())

                result.add_done_callback(collect)
            dispatched = ctx.expire()
            logger.warning(
                "terminal.timeout",
                request_id=call.request_id,
                phase="after_dispatch" if dispatched else "before_dispatch",
            )
            if not dispatched:
                raise BeforeSendError("已收回发送许可，确定未跨发送点") from None
            raise

    def activity(self, start_date: date, end_date: date, call: TerminalCall) -> ActivityEvidence:
        """
        在同一串行槽内采集活动；历史不可证实时可返回独立当日证据和历史缺口原因。
        """
        return self._call(call, lambda ctx: self.adapter.activity(start_date, end_date, ctx))

    def reconciliation(self, start_date: date, end_date: date, call: TerminalCall) -> ReconciliationEvidence:
        """
        活动与资产共同持有一个串行槽及总期限，插件可在这一轮内复用原始表格。
        """
        return self._call(call, lambda ctx: self.adapter.reconciliation(start_date, end_date, ctx))

    def _action(
        self,
        call: TerminalCall,
        work: Callable[[CommandContext], SendEvidence],
        reference: ExternalOrderReference | None = None,
        *,
        remember: bool = False,
    ) -> SendEvidence:
        def once(context: CommandContext) -> SendEvidence:
            proof = work(context)
            if not context.dispatched and proof.status != SendStatus.NOT_SENT:
                return SendEvidence(SendStatus.UNKNOWN, reference, "驱动未提供发送点证据")
            if context.dispatched and proof.status == SendStatus.NOT_SENT:
                return SendEvidence(SendStatus.UNKNOWN, reference, "跨发送点后不能证明未发送")
            return proof

        def late(proof: SendEvidence) -> None:
            if call.request_id:
                with self._late_lock:
                    self._late[call.request_id] = proof

        try:
            return self._call(call, once, late=late if remember else None)
        except AccountIdentityError:
            return SendEvidence(SendStatus.NOT_SENT, reference, "终端原账户或日期核验失败，未发送")
        except BeforeSendError:
            return SendEvidence(SendStatus.NOT_SENT, reference, "在发送点之前停止，未发送")
        except Exception:  # noqa: BLE001  未知动作只能查询核对，不能回显驱动异常或补发。
            return SendEvidence(SendStatus.UNKNOWN, reference, "未确认终端动作结果")

    def send(self, request: OrderRequest, call: TerminalCall) -> SendEvidence:
        """
        单次下单，迟到结果仅按原 request_id 提供给查询者。
        """
        return self._action(call, lambda ctx: self.adapter.send(request, ctx), remember=True)

    def query(self, reference: ExternalOrderReference | None, call: TerminalCall) -> QueryEvidence:
        """
        优先取同一请求的迟到发送证据，缺少外部身份时不调用驱动猜配。
        """
        with self._late_lock:
            late = self._late.pop(call.request_id, None)
        if late is not None:
            return QueryEvidence(late_send=late)
        if reference is None:
            return QueryEvidence()
        return self._call(call, lambda ctx: self.adapter.query(reference, ctx))

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, call: TerminalCall) -> SendEvidence:
        """
        单次撤单，超时后由原单查询核对，不自动补发。
        """
        return self._action(call, lambda ctx: self.adapter.cancel(request, reference, ctx), reference)

    def close(self) -> None:
        """
        撤销新发送许可并等待在途调用退出；不调用插件容器的 close()，可重复调用。
        """
        self._closed = True
        with self._slot:
            return
