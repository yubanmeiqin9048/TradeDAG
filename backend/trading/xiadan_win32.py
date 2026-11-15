"""
当前 xiadan 版本的窗口消息委托与查询表格适配。
"""

import ctypes
import importlib
import sys
import time
import warnings
from pathlib import Path
from typing import Any

from trading.market_data import SourceError


class XiadanWindows:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._window: Any = None

    def window(self) -> Any:
        if sys.platform != "win32":
            raise SourceError("terminal_platform", "xiadan 仅支持 Windows。")
        from pywinauto import Application

        if self._window is not None and ctypes.windll.user32.IsWindow(
            self._window.handle
        ):
            return self._window

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            application = Application(backend="win32").connect(
                path=str(self.path), timeout=3
            )
        windows = [
            window
            for window in application.windows()
            if "网上股票交易系统" in window.window_text()
        ]
        if len(windows) != 1:
            raise SourceError(
                "terminal_window_missing", "请保持唯一的 xiadan 交易窗口并手动登录。"
            )
        self._window = windows[0]
        return self._window

    def connected(self) -> bool:
        try:
            self.window()
            return True
        except Exception:
            return False

    def command_control(self) -> Any:
        window = self.window()
        containers = [
            item for item in window.descendants() if item.control_id() == 59422
        ]
        controls = [
            item
            for container in containers
            for item in container.descendants()
            if "RICHEDIT" in item.class_name().upper() and item.control_id() == 2186
        ]
        if len(controls) != 1:
            raise SourceError(
                "terminal_control_missing", "未找到唯一的 xiadan 隐藏命令控件。"
            )
        return controls[0]

    def send(self, command: str) -> str:
        from ctypes import wintypes

        hwnd = self.command_control().handle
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
            if not send(hwnd, kind, first, second, 2, 1000, ctypes.byref(result)):
                raise SourceError(
                    "terminal_timeout", "终端窗口响应超时，须查询核对，不能自动重发。"
                )
            return result.value

        def lines() -> list[str]:
            count = message(0x00BA)
            if count > 20000:
                raise SourceError("terminal_output_invalid", "终端回显行数异常。")
            output = []
            for index in range(count):
                buffer = ctypes.create_unicode_buffer(4096)
                buffer[0] = chr(4095)
                length = message(0x00C4, index, ctypes.addressof(buffer))
                output.append("".join(buffer[:length]).strip())
            return output

        clear_buttons = [
            item
            for item in self.window().descendants()
            if item.control_id() == 2440 and item.window_text() == "清空"
        ]
        if len(clear_buttons) != 1:
            raise SourceError(
                "terminal_clear_missing", "未找到命令清空控件，尚未发送。"
            )
        clear_buttons[0].send_message_timeout(0x00F5, timeout=1)
        # 当前版本拒绝 WM_SETTEXT，使用已验证的 WM_CHAR，发送前逐字核对。
        for character in " " + command:
            message(0x0102, ord(character))
        last = lines()[-1].removeprefix("cmd>").strip()
        if last != command:
            raise SourceError("terminal_write_failed", "终端未接受命令，尚未发送。")
        before = len(lines())
        message(0x0100, 13, 0x001C0001)
        message(0x0101, 13, 0xC01C0001)
        deadline = time.monotonic() + 5
        previous = ""
        changed = time.monotonic()
        while time.monotonic() < deadline:
            current = "\n".join(lines()[before:]).replace("cmd>", "").strip()
            if current != previous:
                previous, changed = current, time.monotonic()
            if current and time.monotonic() - changed >= 0.3:
                return current
            time.sleep(0.05)
        raise SourceError("terminal_timeout", "终端未返回结果，委托可能已发送。")

    def navigate(self, page: str) -> Any:
        window = self.window()
        tree = next(
            (
                item
                for item in window.descendants()
                if item.class_name() == "SysTreeView32"
            ),
            None,
        )
        if tree is None:
            raise SourceError("terminal_tree_missing", "交易窗口未提供查询菜单。")
        tree.get_item(["查询[F4]", page]).select()
        time.sleep(0.1)
        return window

    def table(self, page: str) -> str:
        import win32con
        from pywinauto import Desktop
        from pywinauto.controls.menuwrapper import Menu

        # pywin32 提供原生扩展而无类型声明，限制在此 Windows 边界动态加载。
        win32clipboard = importlib.import_module("win32clipboard")
        win32gui = importlib.import_module("win32gui")

        window = self.navigate(page)
        grid = next(
            (
                item
                for item in window.descendants()
                if item.class_name() == "CVirtualGridCtrl" and item.is_visible()
            ),
            None,
        )
        if grid is None:
            raise SourceError("terminal_table_missing", "查询未返回表格，不能记为空。")
        # 菜单刷新由当前券商执行；右键复制适用于 Ctrl+C 无效的版本。
        win32gui.PostMessage(window.handle, 0x0111, 32790, 0)
        time.sleep(0.3)
        sequence = win32clipboard.GetClipboardSequenceNumber()
        win32gui.PostMessage(grid.handle, 0x007B, grid.handle, -1)
        popup = Desktop(backend="win32").window(class_name="#32768")
        popup.wait("visible", timeout=2)
        handle = win32gui.SendMessage(popup.handle, 0x01E1, 0, 0)
        menu = Menu(popup.wrapper_object(), handle, is_main_menu=False)
        copies = [
            item for item in menu.items() if item.text().replace("&", "") == "复制"
        ]
        if len(copies) != 1:
            raise SourceError("terminal_copy_missing", "未找到唯一的表格复制菜单。")
        command_id = copies[0].item_id()
        ctypes.windll.user32.EndMenu()
        win32gui.PostMessage(grid.handle, 0x0111, command_id, 0)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if win32clipboard.GetClipboardSequenceNumber() != sequence:
                win32clipboard.OpenClipboard()
                try:
                    if win32clipboard.IsClipboardFormatAvailable(
                        win32con.CF_UNICODETEXT
                    ):
                        return str(
                            win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                        )
                finally:
                    win32clipboard.CloseClipboard()
            time.sleep(0.05)
        raise SourceError(
            "terminal_copy_failed",
            "表格未复制成功；若有验证码，请在终端手动完成后再查询。",
        )

    def balance(self) -> str:
        window = self.navigate("资金股票")
        values = [
            item.window_text()
            for item in window.descendants()
            if item.control_id() == 1016 and item.is_visible()
        ]
        if len(values) != 1:
            raise SourceError("terminal_balance_missing", "未找到唯一的可用金额控件。")
        return values[0]
