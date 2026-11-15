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


class StorageUnavailable(RuntimeError):
    """
    提交失败或结果无法确认，禁止据此继续发送。
    """
