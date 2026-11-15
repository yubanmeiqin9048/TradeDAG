"""
包含账户数据或凭据的本地文件权限。
"""

import sys
from pathlib import Path


def restrict_to_current_user(path: Path) -> None:
    """
    将文件或目录的访问权限限制为当前运行用户，目录权限由新建子项继承。
    """
    if sys.platform != "win32":
        path.chmod(0o700 if path.is_dir() else 0o600)
        return

    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_token_information = advapi32.GetTokenInformation
    get_token_information.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_token_information.restype = wintypes.BOOL
    convert_sid = advapi32.ConvertSidToStringSidW
    convert_sid.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    convert_sid.restype = wintypes.BOOL
    convert_descriptor = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert_descriptor.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.DWORD),
    ]
    convert_descriptor.restype = wintypes.BOOL
    get_dacl = advapi32.GetSecurityDescriptorDacl
    get_dacl.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.BOOL),
    ]
    get_dacl.restype = wintypes.BOOL
    set_security = advapi32.SetNamedSecurityInfoW
    set_security.argtypes = [
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    set_security.restype = wintypes.DWORD
    local_free = kernel32.LocalFree
    local_free.argtypes = [wintypes.LPVOID]
    local_free.restype = wintypes.LPVOID

    def fail(code: int | None = None) -> None:
        raise OSError(
            ctypes.get_last_error() if code is None else code,
            "无法设置仅当前用户可访问的文件权限。",
        )

    # Windows 8 起提供当前进程令牌伪句柄，无须关闭；TokenUser 为 1。
    token = wintypes.HANDLE(-4)
    size = wintypes.DWORD()
    get_token_information(token, 1, None, 0, ctypes.byref(size))
    if not size.value:
        fail()
    user = ctypes.create_string_buffer(size.value)
    if not get_token_information(token, 1, user, size.value, ctypes.byref(size)):
        fail()
    sid = wintypes.LPWSTR()
    descriptor = wintypes.LPVOID()
    try:
        if not convert_sid(ctypes.c_void_p.from_buffer(user), ctypes.byref(sid)):
            fail()
        inheritance = "OICI" if path.is_dir() else ""
        if not convert_descriptor(
            f"D:P(A;{inheritance};FA;;;{sid.value})",
            1,
            ctypes.byref(descriptor),
            None,
        ):
            fail()
        present, defaulted = wintypes.BOOL(), wintypes.BOOL()
        dacl = wintypes.LPVOID()
        if not get_dacl(
            descriptor,
            ctypes.byref(present),
            ctypes.byref(dacl),
            ctypes.byref(defaulted),
        ):
            fail()
        # 设置文件 DACL 并禁止继承父目录权限。
        error = set_security(str(path.resolve()), 1, 0x80000004, None, None, dacl, None)
        if error:
            fail(error)
    finally:
        if descriptor:
            local_free(descriptor)
        if sid:
            local_free(ctypes.cast(sid, wintypes.LPVOID))
