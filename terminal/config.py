"""
xiadan 本机连接配置；自动授权与本次交易校验由装配和核心管理。
"""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path


@dataclass(frozen=True)
class XiadanConfig:
    """
    account_id 必须与窗口明确身份一致；不使用脱敏尾号绑定账户。
    """

    account_id: str
    path: Path | None = None
    timeout_seconds: float = 5.0
    configured: bool = True

    def __post_init__(self) -> None:
        if self.configured and (not self.account_id or self.account_id != self.account_id.strip()):
            raise ValueError("终端必须配置完整绑定账户身份。")
        if not self.configured and (self.account_id or self.path is not None):
            raise ValueError("未配置终端不能声明绑定账户或路径。")
        if (
            type(self.timeout_seconds) not in (int, float)
            or not isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("终端总时间预算必须为有限正秒数。")
