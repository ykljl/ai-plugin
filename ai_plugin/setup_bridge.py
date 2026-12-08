"""连接插件设置按钮与本地 Windows 归档界面。"""

from collections.abc import Callable  # 标准库可调用类型，描述 MCP 的打开窗口回调。
import json  # 标准库 JSON 模块，供插件启动器读取窗口版 EXE 的登记信息。
from pathlib import Path  # 标准库路径类型，定位当前用户的 AI-Plugin 设置。
import subprocess  # 标准库进程模块，从后台 MCP 打开独立的可见设置窗口。
import sys  # 标准库运行时模块，识别打包运行模式和实际 EXE 的路径。

from .storage import atomic_write  # 项目文件工具，保证客户端能读取完整的登记内容。
from .win_worker import application_directory, launch_command  # 项目 Windows 启动工具。


def register_desktop(settings_path: Path) -> None:
    """打包程序打开时登记自身地址，不选择目录或开启同步。"""
    if not getattr(sys, "frozen", False):
        return
    executable = Path(sys.executable).resolve()
    target = settings_path.with_name("runtime.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps({"app_executable": str(executable)}, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write(target, (payload,))


def folder_setup_opener(settings_path: Path) -> Callable[[], None]:
    """返回无参数的打开窗口回调，目录及导入决定由窗口里的用户提供。"""
    process = None

    def open_setup() -> None:
        """启动可见窗口，当前 MCP 连接重复调用时复用已有窗口。"""
        nonlocal process
        if process is not None and process.poll() is None:
            return
        # 设置窗口不继承 MCP 客户端管道，关闭客户端时也不会等待这个窗口的控制台输出。
        process = subprocess.Popen(
            launch_command("--setup", "--settings", str(settings_path)),
            cwd=application_directory(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return open_setup
