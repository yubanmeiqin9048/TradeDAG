"""
XSHG 交易日：解码新浪 ``klc_td_sh.txt`` 的位流，落本地快照，跨年首次查询时自动重拉。

数据源覆盖 1990-12-19 起、到发布方已公布的最后一个自然日（通常为当年 12-31）。
快照未覆盖当天时尝试重拉一次，失败沿用旧快照；没有可用快照时所有日期均为未知，
不以周几或指数记录推断。
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from contextlib import suppress
from datetime import date, datetime, timedelta
from http.client import HTTPException
from itertools import pairwise
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.request import Request, urlopen

from contracts.common import BEIJING, Problem, Rejected

SINA_URL = "https://finance.sina.com.cn/realstock/company/klc_td_sh.txt"


def _default_cache_file() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home() / ".cache"
    else:
        base = Path(os.environ["XDG_CACHE_HOME"]) if os.environ.get("XDG_CACHE_HOME") else Path.home() / ".cache"
    return base / "tradedag" / "xshg_sessions.txt"


CACHE_FILE = _default_cache_file()

_TIMEOUT_SECONDS = 10
_RETRY_SECONDS = 3600
_EPOCH = date(1970, 1, 1)
_FIRST_SESSION = date(1990, 12, 19)
_OFFSET_DAYS = (_FIRST_SESSION - _EPOCH).days
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_DATELIST = re.compile(r'datelist="([^"]+)"')
_MIN_SESSION = date(1990, 1, 1)
_MAX_SESSION = date(2100, 12, 31)


class _Bits:
    """
    6 bit 一组、组内 LSB-first 的位读取器，复刻新浪 ``hk_js_decode`` 的读取顺序。
    """

    def __init__(self, text: str) -> None:
        self._values = [_ALPHABET.index(ch) for ch in text]
        self._index = 0
        self._offset = 0

    def bit(self) -> bool:
        if self._index >= len(self._values):
            return False
        value = (self._values[self._index] >> self._offset) & 1
        self._offset += 1
        if self._offset >= 6:
            self._offset -= 6
            self._index += 1
        return bool(value)

    def read(self, widths: list[int], signed: list[int] | None = None) -> list[int]:
        """
        按给定位宽依次读取整数；``signed[i]`` 为真时按补码还原第 i 个值。
        """
        signed = signed or []
        result: list[int] = []
        for position, width in enumerate(widths):
            if width <= 0:
                result.append(0)
                continue
            if self._index >= len(self._values):
                break
            value, left = 0, width
            while left > 0:
                take = min(6 - self._offset, left)
                value |= ((self._values[self._index] >> self._offset) & ((1 << take) - 1)) << (width - left)
                self._offset += take
                if self._offset >= 6:
                    self._offset -= 6
                    self._index += 1
                left -= take
            if position < len(signed) and signed[position] and value >= 1 << (width - 1):
                value -= 1 << width
            result.append(value)
        return result

    def varint(self) -> int:
        """
        读取变长整数：先 1 bit 符号，再连续 1 bit 直到 0，长度即后继位宽。
        """
        positive = self.bit()
        length = 1
        while self.bit():
            length += 1
        return length if positive else -length


def decode_datelist(text: str) -> tuple[date, ...]:
    """
    解码新浪 ``datelist`` 字符串为升序交易日。

    :param text: 等号后面、引号内的原始字符串；字母表之外或格式号不符时抛 ``ValueError``。
    :return: 严格递增且无重复的交易日，首日为 1990-12-19。
    :raises ValueError: 字符串不是格式 139 的交易日位流或日期序列不合法。
    """
    bits = _Bits(text)
    header = bits.read([12, 6])
    if len(header) != 2:
        raise ValueError("交易日位流长度不足")
    fmt, version = header
    if fmt != 139 or (63 ^ version) > 1:
        raise ValueError(f"交易日位流格式不符: {fmt}/{version}")
    bounds = bits.read([18, 18])
    if len(bounds) != 2:
        raise ValueError("交易日位流长度不足")
    cursor, end = bounds[0] - 1, bounds[1]
    level, remaining = 0, -1
    days: list[date] = []
    while cursor < end:
        cursor += 1
        if cursor % 7 in (3, 4):
            cursor += 5 - cursor % 7
        current = _EPOCH + timedelta(days=_OFFSET_DAYS + cursor)
        if remaining <= 0:
            if bits.bit():
                level += bits.varint()
            remaining = bits.read([3 * level])[0] + 1
            if not days:
                days.append(current)
                remaining -= 1
        else:
            days.append(current)
        remaining -= 1
    if not days or any(left >= right for left, right in pairwise(days)):
        raise ValueError("交易日序列为空或非递增")
    if days[0] < _MIN_SESSION or days[-1] > _MAX_SESSION:
        raise ValueError(f"交易日超出合理范围: {days[0]}..{days[-1]}")
    return tuple(days)


def _read_cache(path: Path) -> tuple[date, ...]:
    """
    读取本地快照；文件缺失、含非法行或非递增时视为没有快照。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ()
    days: list[date] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            days.append(date.fromisoformat(line))
        except ValueError:
            return ()
    if not days or any(left >= right for left, right in pairwise(days)):
        return ()
    return tuple(days)


def _write_cache(path: Path, days: tuple[date, ...]) -> None:
    """
    原子替换本地快照；写入失败只丢缓存，不影响本次结果。
    """
    temporary = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".xshg-", suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(f"# source={SINA_URL}\n# fetched_at={datetime.now().isoformat(timespec='seconds')}\n")
            file.write("\n".join(day.isoformat() for day in days))
            file.write("\n")
        os.replace(temporary, path)
    except OSError:
        if temporary:
            with suppress(OSError):
                Path(temporary).unlink()


def _fetch_sessions() -> tuple[date, ...]:
    """
    下载并解码新浪交易日文件；网络、响应格式或位流异常向上抛出。
    """
    request = Request(SINA_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        text = response.read(2 * 1024 * 1024).decode("utf-8", "replace")
    match = _DATELIST.search(text)
    if match is None:
        raise ValueError("交易日响应缺少 datelist")
    return decode_datelist(match.group(1))


class _SessionStore:
    """
    本地快照与刷新策略：当天已覆盖则进程内复用，未覆盖时按小时节流重拉。
    """

    def __init__(
        self,
        path: Path = CACHE_FILE,
        *,
        fetch: Callable[[], tuple[date, ...]] = _fetch_sessions,
        today: Callable[[], date] = date.today,
        retry_seconds: float = _RETRY_SECONDS,
    ) -> None:
        self._path = path
        self._fetch = fetch
        self._today = today
        self._retry_seconds = retry_seconds
        self._lock = Lock()
        self._last_attempt: float | None = None
        self._covered: tuple[date, ...] = ()
        self._covered_day: date | None = None

    def sessions(self) -> tuple[date, ...]:
        """
        返回可用快照；跨年后缓存不再覆盖当天，首次查询触发重拉。
        """
        today = self._today()
        if self._covered and self._covered_day == today:
            return self._covered
        with self._lock:
            if self._covered and self._covered_day == today:
                return self._covered
            cached = _read_cache(self._path)
            if cached and cached[-1] >= today:
                self._covered, self._covered_day = cached, today
                return cached
            now = time.monotonic()
            if self._last_attempt is not None and now - self._last_attempt < self._retry_seconds:
                return cached
            self._last_attempt = now
            try:
                fetched = self._fetch()
            except OSError, HTTPException, ValueError, UnicodeError:
                return cached
            _write_cache(self._path, fetched)
            if fetched and fetched[-1] >= today:
                self._covered, self._covered_day = fetched, today
            return fetched


_STORE = _SessionStore()


def _sessions() -> tuple[date, ...]:
    return _STORE.sessions()


def closed_session_cutoff(as_of: datetime) -> date:
    """
    北京时间收盘前只允许查询截至昨天的日终事件。
    """
    bj = as_of.astimezone(BEIJING)
    return bj.date() - timedelta(days=int((bj.hour, bj.minute) < (15, 0)))


class XshgCalendar:
    """
    按快照判定交易日并提供区间内交易日数；快照未覆盖的日期为未知。
    """

    def trading_day(self, day: date) -> Literal["open", "closed", "unknown"]:
        """
        未覆盖的自然日为未知；不以最近的交易日代替。
        """
        sessions = _sessions()
        if not sessions or day < sessions[0] or day > sessions[-1]:
            return "unknown"
        position = bisect_left(sessions, day)
        return "open" if sessions[position] == day else "closed"

    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        """
        返回截至指定日期的最近完整交易日，日期超出本地日历覆盖时拒绝部分结果。
        """
        if count < 1 or self.trading_day(as_of) == "unknown":
            raise Rejected(Problem("missing_input", "交易日历不能覆盖事件窗口。"))
        sessions = _sessions()
        end = bisect_right(sessions, as_of)
        if end < count:
            raise Rejected(Problem("missing_input", "交易日历不能覆盖事件窗口。"))
        return tuple(sessions[end - count : end])

    def held_days(self, bought: date, as_of: date) -> int:
        """
        区间左开右闭，停牌不扣除；超界拒绝，不能返回部分天数。
        """
        if as_of < bought:
            raise Rejected(Problem("invalid", "判定日早于买入日。"))
        if "unknown" in (self.trading_day(bought), self.trading_day(as_of)):
            raise Rejected(Problem("missing_input", "日期超出 XSHG 日历覆盖。"))
        sessions = _sessions()
        return bisect_right(sessions, as_of) - bisect_right(sessions, bought)
