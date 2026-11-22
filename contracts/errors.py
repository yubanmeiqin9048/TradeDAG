"""
跨模块中文错误合同；不回显凭据或底层异常文本。
"""


class StorageUnavailable(RuntimeError):
    """
    提交失败或结果无法确认，禁止据此继续发送。
    """
