"""Windows 后台进程控制与登录启动任务。"""

from contextlib import contextmanager  # 标准库上下文工具，用于确保释放 Windows 句柄。
import ctypes  # 标准库外部函数接口，调用 Windows 互斥量和事件 API。
from ctypes import wintypes  # 标准库 Windows 类型，给系统函数声明准确的参数类型。
import hashlib  # 标准库散列模块，将设置文件路径映射为稳定且不含空格的对象名称。
import os  # 标准库操作系统接口，用于正规化路径和定位 Windows 自带程序。
from pathlib import Path  # 标准库路径类型，用于接收设置文件位置。
import re  # 标准库正则模块，用于从 whoami 结果中提取当前用户的 SID。
import subprocess  # 标准库进程接口，用于执行 Windows 任务计划程序工具。
import sys  # 标准库运行时接口，用于区分源码脚本与独立 EXE。
import tempfile  # 标准库临时文件工具，用于安全写入供任务计划程序读取的 XML。
from typing import Callable, Iterator  # 标准库类型标记，用于描述停止回调及上下文。
import xml.etree.ElementTree as ET  # 标准库 XML 模块，自动转义参数中的路径字符。


_ERROR_ALREADY_EXISTS = 183
_ERROR_FILE_NOT_FOUND = 2
_SYNCHRONIZE = 0x00100000
_EVENT_MODIFY_STATE = 0x0002
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_TASK_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def _kernel_api():
    """载入 kernel32 并声明会用到的系统函数，返回配置好的 DLL 实例。"""
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    signatures = {
        "CreateMutexW": ([wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        "OpenMutexW": ([wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        "ReleaseMutex": ([wintypes.HANDLE], wintypes.BOOL),
        "CreateEventW": ([wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        "OpenEventW": ([wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetEvent": ([wintypes.HANDLE], wintypes.BOOL),
        "WaitForSingleObject": ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes = argtypes
        function.restype = restype
    return kernel


class WorkerControl:
    """让同一份设置只启动一个同步进程，并让界面能请求该进程正常退出。"""

    def __init__(self, settings: Path) -> None:
        """根据 settings 的绝对路径生成本地进程控制对象，不写入聊天目录。"""
        normalized = os.path.normcase(str(settings.resolve()))
        identity = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
        self._mutex = f"Local\\AI-Plugin-{identity}-worker"
        self._stop_event = f"Local\\AI-Plugin-{identity}-stop"
        self._kernel = _kernel_api()

    def running(self) -> bool:
        """返回后台进程是否持有互斥量，对其他系统错误保留原始异常。"""
        handle = self._kernel.OpenMutexW(_SYNCHRONIZE, False, self._mutex)
        if not handle:
            error = ctypes.get_last_error()
            if error == _ERROR_FILE_NOT_FOUND:
                return False
            raise ctypes.WinError(error)
        self._kernel.CloseHandle(handle)
        return True

    def request_stop(self) -> bool:
        """向本插件后台进程发出停止信号，返回信号是否已经发送。"""
        handle = self._kernel.OpenEventW(_EVENT_MODIFY_STATE, False, self._stop_event)
        if not handle:
            error = ctypes.get_last_error()
            if error == _ERROR_FILE_NOT_FOUND:
                return False
            raise ctypes.WinError(error)
        try:
            if not self._kernel.SetEvent(handle):
                raise ctypes.WinError(ctypes.get_last_error())
            return True
        finally:
            self._kernel.CloseHandle(handle)

    @contextmanager
    def acquire(self) -> Iterator[Callable[[], bool] | None]:
        """后台进程持有互斥量并取得停止查询函数，已有同类进程时返回 None。"""
        ctypes.set_last_error(0)
        mutex = self._kernel.CreateMutexW(None, True, self._mutex)
        error = ctypes.get_last_error()
        if not mutex:
            raise ctypes.WinError(error)
        if error == _ERROR_ALREADY_EXISTS:
            self._kernel.CloseHandle(mutex)
            yield None
            return

        try:
            event = self._kernel.CreateEventW(None, True, False, self._stop_event)
            if not event:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                def stop_requested() -> bool:
                    """无等待地检查停止事件，交由同步循环在一轮结束后退出。"""
                    result = self._kernel.WaitForSingleObject(event, 0)
                    if result == _WAIT_OBJECT_0:
                        return True
                    if result == _WAIT_TIMEOUT:
                        return False
                    raise ctypes.WinError(ctypes.get_last_error())

                yield stop_requested
            finally:
                self._kernel.CloseHandle(event)
        finally:
            self._kernel.ReleaseMutex(mutex)
            self._kernel.CloseHandle(mutex)


def launch_command(*arguments: str) -> list[str]:
    """返回启动当前应用的参数。独立 EXE 自己执行，源码版使用 Python 模块入口。"""
    executable = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        return [str(executable), *arguments]

    # Windows 源码模式优先使用同一环境的 pythonw，避免后台任务弹出终端窗口。
    background_python = executable.with_name("pythonw.exe")
    if background_python.is_file():
        executable = background_python
    return [str(executable), "-m", "ai_plugin.desktop", *arguments]


def application_directory() -> Path:
    """返回应用启动目录，独立版使用 EXE 所在目录，源码版使用源码根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _run_windows_tool(tool: str, *arguments: str) -> subprocess.CompletedProcess:
    """执行 System32 中的固定系统工具，不通过 Shell 或搜索当前目录。"""
    system_directory = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    return subprocess.run(
        [str(system_directory / tool), *arguments],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
        timeout=20,
    )


def _current_user_sid() -> str:
    """通过系统工具获取当前 Windows 用户 SID，失败时拒绝创建计划任务。"""
    result = _run_windows_tool("whoami.exe", "/user", "/fo", "csv", "/nh")
    match = re.search(rb'"(S-\d+(?:-\d+)+)"', result.stdout)
    if result.returncode != 0 or match is None:
        raise OSError("读取当前 Windows 用户失败，无法配置登录启动。")
    return match.group(1).decode("ascii")


def _startup_xml(sid: str, command: list[str], working_directory: Path) -> bytes:
    """生成当前用户登录时执行的任务定义，路径用 XML 和 Windows 参数规则转义。"""
    task = ET.Element("Task", {"version": "1.4", "xmlns": _TASK_NAMESPACE})
    registration = ET.SubElement(task, "RegistrationInfo")
    ET.SubElement(registration, "Description").text = "MemoryHub chat archive sync"
    triggers = ET.SubElement(task, "Triggers")
    logon = ET.SubElement(triggers, "LogonTrigger")
    ET.SubElement(logon, "Enabled").text = "true"
    ET.SubElement(logon, "UserId").text = sid
    principals = ET.SubElement(task, "Principals")
    principal = ET.SubElement(principals, "Principal", {"id": "CurrentUser"})
    ET.SubElement(principal, "UserId").text = sid
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = ET.SubElement(task, "Settings")
    for key, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("StartWhenAvailable", "true"),
        ("ExecutionTimeLimit", "PT0S"),
    ):
        ET.SubElement(settings, key).text = value
    actions = ET.SubElement(task, "Actions", {"Context": "CurrentUser"})
    execute = ET.SubElement(actions, "Exec")
    ET.SubElement(execute, "Command").text = command[0]
    ET.SubElement(execute, "Arguments").text = subprocess.list2cmdline(command[1:])
    ET.SubElement(execute, "WorkingDirectory").text = str(working_directory)
    return ET.tostring(task, encoding="utf-16", xml_declaration=True)


def set_login_startup(settings_path: Path, enabled: bool) -> None:
    """为当前用户创建或移除当前配置对应的登录启动计划任务。"""
    sid = _current_user_sid()
    settings_key = hashlib.sha256(
        os.path.normcase(str(settings_path.resolve())).encode("utf-8")
    ).hexdigest()[:12]
    task_name = f"AI-Plugin-{sid}-{settings_key}"
    if not enabled:
        existing = _run_windows_tool("schtasks.exe", "/Query", "/TN", task_name)
        if existing.returncode == 0:
            removed = _run_windows_tool("schtasks.exe", "/Delete", "/TN", task_name, "/F")
            if removed.returncode != 0:
                raise OSError("移除 AI-Plugin 登录任务失败。")
        return

    command = launch_command("--scheduled", "--settings", str(settings_path))
    with tempfile.TemporaryDirectory(prefix="task-", dir=settings_path.parent) as temporary:
        xml_path = Path(temporary) / "startup.xml"
        xml_path.write_bytes(_startup_xml(sid, command, application_directory()))
        created = _run_windows_tool("schtasks.exe", "/Create", "/TN", task_name, "/XML", str(xml_path), "/F")
        if created.returncode != 0:
            raise OSError("创建 AI-Plugin 登录任务失败。仍然可以手动启动同步。")
