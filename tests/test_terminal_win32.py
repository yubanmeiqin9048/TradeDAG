"""
使用 Windows 控件及剪贴板夹具验证消息协议，全程不访问真实窗口。
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from app.host import SystemClock
from contracts.terminal import TerminalCall
from terminal.xiadan.commands import CommandContext
from terminal.xiadan.queries import QueryError
from terminal.xiadan.win32 import XiadanWindows


def window_context() -> CommandContext:
    clock = SystemClock()
    return CommandContext(TerminalCall(clock.monotonic() + 5), clock, lambda: True)


@pytest.mark.parametrize("selected,current", [(1, 123), (0, 123), (1, 456)])
def test_navigation_uses_messages_and_never_falls_back_to_focus(selected: int, current: int) -> None:
    windows = XiadanWindows(Path("offline-xiadan.exe"))
    item = Mock(elem=123)
    item.select.side_effect = AssertionError("不能调用会抢焦点的 select")
    tree = Mock()
    tree.class_name.return_value = "SysTreeView32"
    tree.get_item.return_value = item
    tree.send_message_timeout.side_effect = [selected, current]
    window = Mock()
    window.descendants.return_value = [tree]
    with patch.object(windows, "window", return_value=window):
        if selected and current == item.elem:
            assert windows.navigate("资金股票", window_context()) is window
        else:
            with pytest.raises(QueryError, match="指定查询页"):
                windows.navigate("资金股票", window_context())
    tree.get_item.assert_called_once_with(["查询[F4]", "资金股票"], exact=True)
    item.select.assert_not_called()
    assert tree.send_message_timeout.call_args_list[0].args == (0x110B, 9, 123)


def test_table_copies_directly_without_opening_context_menu() -> None:
    windows = XiadanWindows(Path("offline-xiadan.exe"))
    grid = Mock(handle=12)
    grid.class_name.return_value = "CVirtualGridCtrl"
    grid.is_visible.return_value = True
    window = Mock(handle=11)
    window.descendants.return_value = [grid]
    clipboard = Mock()
    clipboard.GetClipboardSequenceNumber.side_effect = [1, 2]
    clipboard.IsClipboardFormatAvailable.return_value = True
    clipboard.GetClipboardData.return_value = "证券代码\t股票余额\t可用余额\t\r\n"
    gui = Mock()
    with (
        patch.object(windows, "navigate", return_value=window),
        patch.dict("sys.modules", {"win32con": Mock(CF_UNICODETEXT=13), "win32clipboard": clipboard, "win32gui": gui}),
    ):
        assert windows.table("资金股票", window_context()).startswith("证券代码\t")
    assert [call.args for call in gui.PostMessage.call_args_list] == [(11, 0x0111, 32790, 0), (12, 0x0111, 57634, 0)]
    clipboard.CloseClipboard.assert_called_once()


def _account_controls(account: str) -> tuple[Mock, Mock]:
    label = Mock(window_text=lambda: "资金帐户")
    label.control_id.return_value = 1712
    label.class_name.return_value = "Static"
    combo = Mock(window_text=lambda: account)
    combo.control_id.return_value = 1711
    combo.class_name.return_value = "ComboBox"
    parent = Mock()
    parent.children.return_value = [label, combo]
    label.parent.return_value = parent
    return label, combo


def test_identity_requires_full_account_from_label_sibling() -> None:
    windows = XiadanWindows(Path("offline-xiadan.exe"))
    label, combo = _account_controls("00004567")
    window = Mock()
    window.descendants.return_value = [label, combo]
    with patch.object(windows, "window", return_value=window):
        assert windows.identity(window_context()).account_id == "00004567"


def test_identity_rejects_masked_or_multiple_accounts() -> None:
    windows = XiadanWindows(Path("offline-xiadan.exe"))
    masked = Mock(window_text=lambda: "A2****6196")
    masked.control_id.return_value = 1004
    masked.class_name.return_value = "ComboBox"
    window = Mock()
    window.descendants.return_value = [masked]
    with patch.object(windows, "window", return_value=window), pytest.raises(QueryError):
        windows.identity(window_context())

    first, first_combo = _account_controls("00004567")
    second, second_combo = _account_controls("00005678")
    window.descendants.return_value = [first, first_combo, second, second_combo]
    with patch.object(windows, "window", return_value=window), pytest.raises(QueryError):
        windows.identity(window_context())
