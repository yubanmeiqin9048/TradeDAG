"""
xiadan Windows 系统边界与离线传输合同；导入不访问窗口。
"""

import ctypes
import importlib
import re
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from terminal.xiadan.commands import BeforeSendError, CommandContext, CommandControl
from terminal.xiadan.queries import QueryError


@dataclass(frozen=True)
class QueryIdentity:
    """
    从终端明确取得的完整资金账号；窗口不提供交易日期时由查询日承担。
    """

    account_id: str


class QueryControl(Protocol):
    """
    原始窗口查询边界，字段解释归查询转换层。
    """

    def identity(self, context: CommandContext) -> QueryIdentity:
        """
        读取会话实际账户，缺失时拒绝推断。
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

    def _connected(self, context: CommandContext) -> Any:
        from pywinauto import Application

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            return Application(backend="win32").connect(path=str(self.path), timeout=min(3, context.remaining()))

    def window(self, context: CommandContext) -> Any:
        context.check()
        if self._window is not None and ctypes.windll.user32.IsWindow(self._window.handle):
            return self._window

        application = self._connected(context)
        candidates = list(application.windows())
        titled = [item for item in candidates if "网上股票交易系统" in item.window_text()]
        with_cli = [item for item in candidates if self._cli_handle(item)]
        visible = [
            item for item in candidates if item.is_visible() and item.class_name().startswith(("Afx:", "#32770"))
        ]
        # 真实交易窗标题可能暂时为空；以同进程内是否挂有隐藏 CLI 为准。
        for pool in (titled, with_cli, visible):
            if len(pool) == 1:
                self._window = pool[0]
                return self._window
        if titled:
            self._window = titled[0]
            return self._window
        raise QueryError("未找到唯一的 xiadan 交易窗口，请保持程序运行并手动登录。")

    @staticmethod
    def _cli_handle(window: Any) -> int:
        try:
            return int(ctypes.windll.user32.GetDlgItem(window.handle, 59422) or 0)
        except Exception:  # noqa: BLE001 — 窗口句柄失效时按无 CLI 处理
            return 0

    def command_control(self, context: CommandContext) -> Any:
        context.check()
        window = self.window(context)
        candidates = [
            item
            for item in window.descendants()
            if "RICHEDIT" in item.class_name().upper() and item.control_id() == 2186
        ]
        if len(candidates) == 1:
            return candidates[0]
        # CLI 在部分版本不挂在可见主窗体下，按同一进程的其它顶层窗口再找一次。
        application = self._connected(context)
        for other in application.windows():
            if other.handle == window.handle:
                continue
            if not other.is_visible() and "网上股票交易系统" not in other.window_text():
                continue
            found = [
                item
                for item in other.descendants()
                if "RICHEDIT" in item.class_name().upper() and item.control_id() == 2186
            ]
            candidates.extend(found)
        if len(candidates) != 1:
            raise QueryError("未找到唯一的 xiadan 隐藏命令控件。")
        return candidates[0]

    def send(self, command: str, context: CommandContext) -> str:
        from ctypes import wintypes

        context.check()
        window = self.window(context)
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
        post = user32.PostMessageW
        post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        post.restype = wintypes.BOOL

        def message(hwnd: int, kind: int, first: int = 0, second: int = 0) -> int:
            result = ctypes.c_size_t()
            timeout = max(1, min(1000, int(context.remaining() * 1000)))
            if not send(hwnd, kind, first, second, 2, timeout, ctypes.byref(result)):
                raise QueryError("终端窗口响应超时，须查询核对，不能自动重发。")
            return result.value

        control = self.command_control(context)
        hwnd = control.handle

        def lines() -> list[str]:
            count = message(hwnd, 0x00BA)
            if count > 20000:
                raise QueryError("终端回显行数异常。")
            output = []
            for index in range(count):
                buffer = ctypes.create_unicode_buffer(4096)
                buffer[0] = chr(4095)
                length = message(hwnd, 0x00C4, index, ctypes.addressof(buffer))
                output.append("".join(buffer[:length]).strip())
            return output

        # 隐藏的“清空”按钮会复位整个命令回显区，是本版本可靠的清空方式。
        clear_buttons = [
            item for item in window.descendants() if item.control_id() == 2440 and item.window_text() == "清空"
        ]
        if len(clear_buttons) != 1:
            raise BeforeSendError("未找到命令清空控件，尚未发送。")
        clear_buttons[0].send_message_timeout(0x00F5, timeout=min(1, context.remaining()))
        cleared = time.monotonic() + 1
        while time.monotonic() < cleared:
            current = lines()
            if not current or current[-1] in ("", "cmd>"):
                break
            time.sleep(min(0.02, context.remaining()))
        else:
            raise BeforeSendError("命令输入框未清空，尚未发送。")

        # 当前版本拒绝 WM_SETTEXT，使用已验证的 WM_CHAR，发送前逐字核对。
        for character in " " + command:
            context.check()
            message(hwnd, 0x0102, ord(character))
        last = lines()[-1].removeprefix("cmd>").strip()
        if last != command:
            raise BeforeSendError("终端未接受命令，尚未发送。")
        before = len(lines())
        context.before_send()
        post(hwnd, 0x0100, 13, 0x001C0001)
        post(hwnd, 0x0101, 13, 0xC01C0001)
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
        trees = [item for item in window.descendants() if item.class_name() == "SysTreeView32"]
        ordered = [item for item in trees if item.is_visible()] + [item for item in trees if not item.is_visible()]
        selected = None
        for tree in ordered:
            try:
                selected = tree, tree.get_item(["查询[F4]", page], exact=True)
                break
            # pywinauto 的树查找异常类型随版本变化，未命中就换下一棵树继续。
            except Exception:  # noqa: BLE001, S112 — 未命中该棵树就继续
                continue
        if selected is None:
            raise QueryError("交易窗口未提供查询菜单。")
        tree, item = selected
        # 不调用 select()：pywinauto 会先抢前台焦点并移动鼠标。
        changed = tree.send_message_timeout(0x110B, 9, item.elem, timeout=min(1, context.remaining()))
        current = tree.send_message_timeout(0x110A, 9, 0, timeout=min(1, context.remaining()))
        if not changed or current != item.elem:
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
        self._pause(context, 0.5)
        sequence = win32clipboard.GetClipboardSequenceNumber()
        # 57634 是已在 xiadan 2023.03.30.0 实机核对的“复制”命令。
        win32gui.PostMessage(grid.handle, 0x0111, 57634, 0)
        deadline = min(context.call.deadline, context.clock.monotonic() + 3)
        while context.clock.monotonic() < deadline:
            context.check()
            if win32clipboard.GetClipboardSequenceNumber() != sequence:
                try:
                    win32clipboard.OpenClipboard()
                    try:
                        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                            return str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
                    finally:
                        win32clipboard.CloseClipboard()
                # 剪贴板可能被其它进程短暂占用，下一次轮询继续尝试。
                except Exception:  # noqa: BLE001, S110 — 剪贴板被占用时下轮重试
                    pass
            self._pause(context, 0.05)
        raise QueryError(
            "表格未复制成功；若有验证码，请在终端手动完成后再查询。",
        )

    def _funds_value(self, control_id: int, label: str, context: CommandContext) -> str:
        """
        读取资金股票页唯一的可见金额控件；不把隐藏页面的旧值当本次证据。
        """
        window = self.navigate("资金股票", context)
        values = [
            item.window_text() for item in window.descendants() if item.control_id() == control_id and item.is_visible()
        ]
        if len(values) != 1:
            raise QueryError(f"未找到唯一的{label}控件。")
        return values[0]

    def balance(self, context: CommandContext) -> str:
        """
        读取资金股票页可用金额的元文本，不使用剪贴板或键鼠输入。
        """
        return self._funds_value(1016, "可用金额", context)

    def frozen_cash(self, context: CommandContext) -> str:
        """
        读取资金股票页冻结金额的元文本；缺字段报错，不取零。
        """
        return self._funds_value(1013, "冻结金额", context)

    def identity(self, context: CommandContext) -> QueryIdentity:
        """
        只接受窗口明确提供的完整资金账号；脱敏尾号不能替代完整身份。
        """
        window = self.window(context)
        accounts: set[str] = set()
        for item in window.descendants():
            if item.window_text().strip() not in ("资金帐户", "资金账户", "资金账号", "资金帐号"):
                continue
            parent = item.parent()
            if parent is None:
                continue
            for sibling in parent.children():
                value = sibling.window_text().strip()
                if sibling.control_id() != item.control_id() and re.fullmatch(r"[0-9]{4,20}", value):
                    accounts.add(value)
        if len(accounts) != 1:
            raise QueryError("终端未提供唯一完整资金账号，不能以脱敏尾号或本机日期替代。")
        return QueryIdentity(accounts.pop())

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
