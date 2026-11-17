"""
双源行情的本机连接校验；主机探测不属于构造阶段。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketConfig:
    """
    默认使用 eltdx 内置服务器列表；主机和端口须同时提供才能覆盖默认选择。
    """

    host: str | None = None
    port: int | None = None

    def __post_init__(self) -> None:
        if self.host is None and self.port is None:
            return
        if (
            not isinstance(self.host, str)
            or not self.host.strip()
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
        ):
            raise ValueError("行情连接字段无效。")
