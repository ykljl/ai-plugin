"""为 Windows MCP 子进程提供独立的 UTF-8 标准输入输出流。"""

from collections.abc import Iterator  # 标准库迭代类型，用于标注上下文管理器的返回值。
from contextlib import contextmanager  # 标准库装饰器，离开上下文后自动关闭所开的流。
import ctypes  # 标准库原生接口，用于读取进程继承的 Windows 句柄。
from ctypes import wintypes  # 标准库 Windows 类型，保持句柄和整数参数的位宽正确。
import msvcrt  # Windows 上的标准库扩展，把原生句柄转为 Python 可使用的文件描述符。
import os  # 标准库系统模块，将二进制文件描述符包装成文本流。
from typing import TextIO  # 标准库类型，描述按行读取与写入的接口。


def _open_standard_pipe(number: int, mode: str) -> TextIO:
    """复制 Windows 标准句柄，返回调用方负责关闭的 UTF-8 文本流。

    number 对应标准输入或输出，mode 为读取 r 或写入 w。
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.DuplicateHandle.argtypes = [
        wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
    ]
    kernel.DuplicateHandle.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    inherited = kernel.GetStdHandle(number)
    if inherited in (None, ctypes.c_void_p(-1).value):
        raise OSError("MCP 需要由客户端提供标准输入和输出管道。")

    process = kernel.GetCurrentProcess()
    copied = wintypes.HANDLE()
    # 复制权限，同时禁止子进程再继承；关闭文本流时不会关闭原始句柄。
    duplicate_same_access = 0x00000002
    if not kernel.DuplicateHandle(
        process, inherited, process, ctypes.byref(copied), 0, False, duplicate_same_access
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    # 二进制描述符避免 Windows 的 CRT 把 LF 改成 CRLF，文本层统一按 UTF-8 编解码。
    access = os.O_RDONLY if mode == "r" else os.O_WRONLY
    try:
        descriptor = msvcrt.open_osfhandle(copied.value, access | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        kernel.CloseHandle(copied)
        raise

    try:
        return os.fdopen(descriptor, mode, buffering=1, encoding="utf-8", newline="\n")
    except BaseException:
        os.close(descriptor)
        raise


@contextmanager
def mcp_streams() -> Iterator[tuple[TextIO, TextIO]]:
    """提供 MCP 读写流，包括 pythonw 与 PyInstaller 无控制台模式。

    直接使用宿主为进程提供的标准句柄，入口无需依赖 sys.stdin 或 sys.stdout。
    """
    with _open_standard_pipe(-10, "r") as reader, _open_standard_pipe(-11, "w") as writer:
        yield reader, writer
