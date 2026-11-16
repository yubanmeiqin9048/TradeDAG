"""
跨模块中文错误合同；不回显凭据或底层异常文本。
"""


class RequestConflict(ValueError):
    """
    请求身份已用于不同操作或目标。
    """


class ContractViolation(ValueError):
    """
    阶段身份、证据或必要准入不满足合同。
    """

    def __init__(self, message: str, *, fields: tuple[str, ...] = ()) -> None:
        """
        字段定位由校验者提供，管理层不从错误文案猜测路径。
        """
        super().__init__(message)
        self.fields = fields


class StorageUnavailable(RuntimeError):
    """
    提交失败或结果无法确认，禁止据此继续发送。
    """
