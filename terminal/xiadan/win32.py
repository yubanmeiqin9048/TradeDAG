"""
xiadan Windows 系统边界与离线传输合同；导入不访问窗口。
"""

import ctypes
import importlib
import re
import sys
import time
import warnings
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from terminal.xiadan.commands import BeforeSendError, CommandContext, CommandControl
from terminal.xiadan.queries import QueryError, row_date


@dataclass(frozen=True)
class QueryIdentity:
    """
    从终端明确取得的完整账户及查询日期，不能由本地请求补写。
    """

    account_id: str
    trading_date: date


class QueryControl(Protocol):
    """
    原始窗口查询边界，字段解释归查询转换层。
    """

    def identity(self, context: CommandContext) -> QueryIdentity:
        """
        读取会话实际账户和日期，缺失时拒绝推断。
        """
        ...

    def table(self, page: str, context: CommandContext) -> str:
        """
        返回指定页完整表格原文。
        """
        ...

    def balance(self, context: CommandContext) -> str:
        """
        返回元单位可用现金文本。
        """
        ...

    def close(self) -> None:
        """
        释放连接资源，不退出用户交易程序。
        """
        ...


class WindowControl(QueryControl, CommandControl, Protocol):
    """
    同一窗口会话同时提供命令和查询，供适配器统一串行。
    """


class XiadanWindows:
    """
    只通过窗口消息工作，不激活前台；构造不连接窗口。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._window: Any = None

    def window(self, context: CommandContext) -> Any:
        context.check()
        if sys.platform != "win32":
            raise QueryError("xiadan 仅支持 Windows。")
        from pywinauto import Application

        if self._window is not None and ctypes.windll.user32.IsWindow(self._window.handle):
            return self._window

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            application = Application(backend="win32").connect(path=str(self.path), timeout=min(3, context.remaining()))
        windows = [window for window in application.windows() if "网上股票交易系统" in window.window_text()]
        if len(windows) != 1:
            raise QueryError("请保持唯一的 xiadan 交易窗口并手动登录。")
        self._window = windows[0]
        return self._window

    def command_control(self, context: CommandContext) -> Any:
        context.check()
        window = self.window(context)
        containers = [item for item in window.descendants() if item.control_id() == 59422]
        controls = [
            item
            for container in containers
            for item in container.descendants()
            if "RICHEDIT" in item.class_name().upper() and item.control_id() == 2186
        ]
        if len(controls) != 1:
            raise QueryError("未找到唯一的 xiadan 隐藏命令控件。")
        return controls[0]

    def send(self, command: str, context: CommandContext) -> str:
        if sys.platform != "win32":
            raise BeforeSendError("xiadan 仅支持 Windows，尚未发送。")
        from ctypes import wintypes

        context.check()
        hwnd = self.command_control(context).handle
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send = user32.SendMessageTimeoutW
        send.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send.restype = wintypes.LPARAM

        def message(kind: int, first: int = 0, second: int = 0) -> int:
            result = ctypes.c_size_t()
            timeout = max(1, min(1000, int(context.remaining() * 1000)))
            if not send(hwnd, kind, first, second, 2, timeout, ctypes.byref(result)):
                raise QueryError("终端窗口响应超时，须查询核对，不能自动重发。")
            return result.value

        def lines() -> list[str]:
            count = message(0x00BA)
            if count > 20000:
                raise QueryError("终端回显行数异常。")
            output = []
            for index in range(count):
                buffer = ctypes.create_unicode_buffer(4096)
                buffer[0] = chr(4095)
                length = message(0x00C4, index, ctypes.addressof(buffer))
                output.append("".join(buffer[:length]).strip())
            return output

        clear_buttons = [
            item
            for item in self.window(context).descendants()
            if item.control_id() == 2440 and item.window_text() == "清空"
        ]
        if len(clear_buttons) != 1:
            raise BeforeSendError("未找到命令清空控件，尚未发送。")
        clear_buttons[0].send_message_timeout(0x00F5, timeout=min(1, context.remaining()))
        # 当前版本拒绝 WM_SETTEXT，使用已验证的 WM_CHAR，发送前逐字核对。
        for character in " " + command:
            context.check()
            message(0x0102, ord(character))
        last = lines()[-1].removeprefix("cmd>").strip()
        if last != command:
            raise BeforeSendError("终端未接受命令，尚未发送。")
        before = len(lines())
        context.before_send()
        message(0x0100, 13, 0x001C0001)
        message(0x0101, 13, 0xC01C0001)
        deadline = context.call.deadline
        previous = ""
        changed = time.monotonic()
        while context.clock.monotonic() < deadline:
            current = "\n".join(lines()[before:]).replace("cmd>", "").strip()
            if current != previous:
                previous, changed = current, time.monotonic()
            if current and time.monotonic() - changed >= 0.3:
                return current
            time.sleep(min(0.05, context.remaining()))
        raise QueryError("终端未返回结果，委托可能已发送。")

    def navigate(self, page: str, context: CommandContext) -> Any:
        """
        通过树控件消息切换查询页，不激活窗口或注入键鼠输入。
        """
        context.check()
        window = self.window(context)
        tree = next(
            (item for item in window.descendants() if item.class_name() == "SysTreeView32"),
            None,
        )
        if tree is None:
            raise QueryError("交易窗口未提供查询菜单。")
        item = tree.get_item(["查询[F4]", page], exact=True)
        # 不调用 select()：pywinauto 会先抢前台焦点并移动鼠标。
        selected = tree.send_message_timeout(0x110B, 9, item.elem, timeout=min(1, context.remaining()))
        current = tree.send_message_timeout(0x110A, 9, 0, timeout=min(1, context.remaining()))
        if not selected or current != item.elem:
            raise QueryError("终端未切换到指定查询页，已取消本次读取。")
        self._pause(context, 0.1)
        return window

    def table(self, page: str, context: CommandContext) -> str:
        """
        刷新并复制当前版本的查询表格，不弹出菜单；会覆盖系统剪贴板。
        """
        # pywin32 提供原生扩展而无类型声明，限制在此 Windows 边界动态加载。
        win32con = importlib.import_module("win32con")
        win32clipboard = importlib.import_module("win32clipboard")
        win32gui = importlib.import_module("win32gui")

        window = self.navigate(page, context)
        grid = next(
            (item for item in window.descendants() if item.class_name() == "CVirtualGridCtrl" and item.is_visible()),
            None,
        )
        if grid is None:
            raise QueryError("查询未返回表格，不能记为空。")
        # 当前版本的工具栏刷新命令；直接发送表格复制命令，避免菜单抢焦点。
        win32gui.PostMessage(window.handle, 0x0111, 32790, 0)
        self._pause(context, 0.3)
        sequence = win32clipboard.GetClipboardSequenceNumber()
        # 57634 是已在 xiadan 2023.03.30.0 实机核对的“复制”命令。
        win32gui.PostMessage(grid.handle, 0x0111, 57634, 0)
        deadline = min(context.call.deadline, context.clock.monotonic() + 3)
        while context.clock.monotonic() < deadline:
            context.check()
            if win32clipboard.GetClipboardSequenceNumber() != sequence:
                win32clipboard.OpenClipboard()
                try:
                    if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                        return str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
                finally:
                    win32clipboard.CloseClipboard()
            self._pause(context, 0.05)
        raise QueryError(
            "表格未复制成功；若有验证码，请在终端手动完成后再查询。",
        )

    def balance(self, context: CommandContext) -> str:
        """
        读取资金股票页可用金额的元文本，不使用剪贴板或键鼠输入。
        """
        window = self.navigate("资金股票", context)
        values = [
            item.window_text() for item in window.descendants() if item.control_id() == 1016 and item.is_visible()
        ]
        if len(values) != 1:
            raise QueryError("未找到唯一的可用金额控件。")
        return values[0]

    def identity(self, context: CommandContext) -> QueryIdentity:
        """
        只接受明确的完整账户和交易日期，未知布局须独立验收后适配。
        """
        accounts, dates = set(), set()
        for item in self.window(context).descendants():
            text = item.window_text()
            account = re.fullmatch(r"(?:资金账号|资金帐号)[:：]\s*([a-zA-Z0-9_-]+)", text)
            day = re.fullmatch(r"交易日期[:：]\s*([0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})", text)
            if account:
                accounts.add(account[1])
            if day:
                dates.add(row_date(day[1]))
        if len(accounts) != 1 or len(dates) != 1:
            raise QueryError("未找到唯一完整账户及明确交易日期，须核验窗口布局。")
        return QueryIdentity(accounts.pop(), dates.pop())

    @staticmethod
    def _pause(context: CommandContext, seconds: float) -> None:
        context.check()
        time.sleep(min(seconds, context.remaining()))
        context.check()

    def close(self) -> None:
        """
        仅释放本地窗口引用，不关闭用户程序或退出账户。
        """
        self._window = None
