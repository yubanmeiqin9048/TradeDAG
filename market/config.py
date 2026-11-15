"""
双源行情的本机连接校验；主机探测不属于构造阶段。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketConfig:
    """
    明确选定 eltdx 主机和端口，不在启动时自动选择服务器。
    """

    host: str
    port: int

    def __post_init__(self) -> None:
        if not self.host.strip() or type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("行情连接字段无效。")
