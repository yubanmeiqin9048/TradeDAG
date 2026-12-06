"""
使用 Eltdx 原生读取装配宿主行情服务的兼容入口，供工作台在插件化完成前直接接线。
"""

from typing import Any

from contracts.common import Clock

from .eltdx import EltdxReader
from .service import MarketService


class EltdxMarket(MarketService):
    """
    组合宿主 MarketService 与 EltdxReader，保持工作台现有装配与关闭接口不变。
    """

    def __init__(self, clock: Clock, *, client: Any, source: str = "eltdx") -> None:
        self._eltdx = EltdxReader(clock, client=client, source=source)
        super().__init__(clock, self._eltdx, source=source)

    def close(self) -> None:
        """
        先排空宿主在途调用，再回收 Eltdx 请求槽工作线程。
        """
        super().close()
        self._eltdx.drain()

    def drain(self) -> None:
        """
        关闭并排空全部在途读取与底层请求槽。
        """
        self.close()
