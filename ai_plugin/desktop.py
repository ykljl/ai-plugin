"""Windows 首次设置界面与后台同步入口。"""

import argparse  # 标准库命令行工具，用于选择图形界面、前台运行和定时启动模式。
from dataclasses import dataclass  # 标准库数据类，用于保存用户选择的文件夹和启动选项。
import json  # 标准库 JSON 工具，将本地设置保存为可读文件。
import os  # 标准库操作系统工具，用于定位本地用户设置目录和同步文件写入。
from pathlib import Path  # 标准库路径类型，用于处理 Windows 目录和 Unicode 文件名。
import subprocess  # 标准库进程工具，用于在独立后台进程中执行同步。
import sys  # 标准库运行时工具，用于判断源码模式下是否能输出错误。
import tempfile  # 标准库临时文件工具，用于原子更新本地设置文件。
import tkinter as tk  # 标准库 GUI 模块，用于呈现目录选择和同步状态。
from tkinter import filedialog, messagebox, ttk  # 标准库界面组件，提供原生目录对话框和控件。

from . import app  # 项目同步模块，负责读取来源并持续生成 AI-ALL.txt。
from .mcp import serve  # 项目 MCP 服务，向其他 AI 提供只读的共享记忆搜索。
from .stdio import mcp_streams  # 项目 Windows 管道适配，将客户端提供的管道作为 UTF-8 流。
from .win_worker import (  # 项目 Windows 模块，提供后台控制和登录任务配置。
    WorkerControl,
    application_directory,
    launch_command,
    set_login_startup,
)


@dataclass(frozen=True)
class DesktopSettings:
    """用户设置只记录输出位置和是否登录启动。"""

    output: Path
    start_at_login: bool = False


def _default_settings_path() -> Path:
    """返回当前用户的设置路径，用户选择的聊天文件夹内只保存归档数据。"""
    user_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return user_data / "AI-Plugin" / "settings.json"


def _load_settings(path: Path) -> DesktopSettings | None:
    """加载并校验设置。文件尚未建立时返回 None，损坏时明确报告错误。"""
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (
        not isinstance(settings, dict)
        or not isinstance(settings.get("output"), str)
        or not settings["output"]
        or not isinstance(settings.get("start_at_login"), bool)
    ):
        raise ValueError("无法识别 AI-Plugin 设置文件。")
    output = Path(settings["output"])
    if not output.is_absolute():
        raise ValueError("设置中的归档位置必须是绝对路径。")
    return DesktopSettings(output, settings["start_at_login"])


def _save_settings(path: Path, settings: DesktopSettings) -> None:
    """在同一目录完整写入 UTF-8 设置，再替换旧文件，避免启动时读取到半份设置。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data_fields = {"output": str(settings.output), "start_at_login": settings.start_at_login}
    if getattr(sys, "frozen", False):
        # 保存用户实际放置 EXE 的位置。AI 客户端插件通过这个地址启动本地只读服务。
        data_fields["app_executable"] = str(Path(sys.executable).resolve())
    data = json.dumps(
        data_fields,
        ensure_ascii=False,
        indent=2,
    )
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".settings-", suffix=".tmp", delete=False
        ) as temporary:
            temp_path = Path(temporary.name)
            temporary.write(data + "\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


class DesktopWindow:
    """用独立后台进程归档，关闭窗口后仍可继续同步。"""

    def __init__(self, root: tk.Tk, settings_path: Path) -> None:
        """装配窗口和状态控件，周期性观察当前配置对应的后台进程。"""
        self.root = root
        self.settings_path = settings_path
        self.control = WorkerControl(settings_path)
        self.settings = _load_settings(settings_path)
        self.process: subprocess.Popen | None = None
        self.stopping = False
        self.status = tk.StringVar(value="请选择保存聊天记录的文件夹。")
        self.output = tk.StringVar(value=str(self.settings.output) if self.settings else "")
        self.auto_start = tk.BooleanVar(value=self.settings.start_at_login if self.settings else False)

        root.title("AI-Plugin · 聊天归档")
        root.minsize(560, 280)
        panel = ttk.Frame(root, padding=22)
        panel.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="聊天归档", font=("Microsoft YaHei UI", 18)).grid(columnspan=2, sticky="w")
        ttk.Label(panel, text="归档文件夹").grid(row=1, column=0, sticky="w", pady=(16, 4))
        ttk.Entry(panel, textvariable=self.output, state="readonly").grid(row=2, column=0, sticky="ew")
        self.choose_button = ttk.Button(panel, text="选择…", command=self.choose_output)
        self.choose_button.grid(row=2, column=1, padx=(8, 0))
        self.login_check = ttk.Checkbutton(panel, text="登录 Windows 后自动启动同步", variable=self.auto_start)
        self.login_check.grid(row=3, column=0, columnspan=2, sticky="w", pady=(14, 8))

        buttons = ttk.Frame(panel)
        buttons.grid(row=4, column=0, columnspan=2, sticky="w", pady=(2, 10))
        self.start_button = ttk.Button(buttons, text="保存并启动", command=self.start)
        self.start_button.grid(row=0, column=0)
        self.stop_button = ttk.Button(buttons, text="停止同步", command=self.stop)
        self.stop_button.grid(row=0, column=1, padx=8)
        self.open_button = ttk.Button(buttons, text="打开 AI-ALL.txt", command=self.open_archive)
        self.open_button.grid(row=0, column=2)
        self.save_button = ttk.Button(buttons, text="仅保存设置", command=self.save_configuration)
        self.save_button.grid(row=0, column=3, padx=(8, 0))
        ttk.Label(panel, textvariable=self.status, wraplength=500).grid(row=5, column=0, columnspan=2, sticky="w")
        self.refresh()

    def choose_output(self) -> None:
        """让用户通过 Windows 目录对话框明确选择聊天归档位置。"""
        selected = filedialog.askdirectory(
            parent=self.root,
            title="选择保存合并聊天记录的文件夹",
            initialdir=self.output.get() or str(Path.home()),
            mustexist=True,
        )
        if selected:
            self.output.set(str(Path(selected).resolve()))
            self.status.set("请确认目录后保存并启动。")

    def save_configuration(self) -> bool:
        """验证目录并应用登录选项，保存成功时返回 True。"""
        try:
            if not self.output.get():
                raise ValueError("请先选择归档文件夹。")
            output = Path(self.output.get())
            if not output.is_dir():
                raise ValueError("归档位置不可用。请选择一个存在的文件夹。")
            settings = DesktopSettings(output, self.auto_start.get())
            was_enabled = bool(self.settings and self.settings.start_at_login)
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            if settings.start_at_login or was_enabled:
                set_login_startup(self.settings_path, settings.start_at_login)
            try:
                _save_settings(self.settings_path, settings)
            except OSError:
                # 设置无法持久化时恢复登录任务，避免下次启动读取不同的配置。
                if was_enabled != settings.start_at_login:
                    set_login_startup(self.settings_path, was_enabled)
                raise
            self.settings = settings
            self.status.set("设置已保存。")
            return True
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            messagebox.showerror("保存设置失败", str(error), parent=self.root)
            return False

    def start(self) -> None:
        """保存配置后启动独立后台进程，使关闭窗口不会停止同步。"""
        if not self.save_configuration():
            return
        try:
            self.process = subprocess.Popen(
                launch_command("--scheduled", "--settings", str(self.settings_path)),
                cwd=application_directory(),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.status.set("正在启动后台同步…")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            messagebox.showerror("启动失败", str(error), parent=self.root)

    def stop(self) -> None:
        """通知后台完成当前一轮后退出，保持当前归档内容。"""
        try:
            self.stopping = self.control.request_stop()
            self.status.set("等待当前一轮同步结束…" if self.stopping else "后台同步已停止。")
        except OSError as error:
            messagebox.showerror("停止失败", str(error), parent=self.root)

    def open_archive(self) -> None:
        """用系统默认程序打开当前目录中的单文件归档。"""
        target = Path(self.output.get()) / "AI-ALL.txt"
        try:
            if target.is_file():
                os.startfile(target)
        except OSError as error:
            messagebox.showerror("打开失败", str(error), parent=self.root)

    def refresh(self) -> None:
        """更新按钮和后台状态。等待系统事件时，将控制权还给 Tk 事件循环。"""
        try:
            running = self.control.running()
            starting = self.process is not None and self.process.poll() is None
            if running and not self.stopping:
                self.status.set("同步正在运行。关闭本窗口后，后台会继续写入 AI-ALL.txt。")
            elif self.stopping and not running:
                self.stopping = False
                self.status.set("后台同步已停止。")
            if self.process is not None and self.process.poll() is not None:
                if self.process.returncode and not self.stopping:
                    self.status.set("后台进程已退出。请检查归档目录是否可写，再重新启动。")
                self.process = None
            can_configure = not running and not starting
            self.choose_button.configure(state="normal" if can_configure else "disabled")
            self.login_check.configure(state="normal" if can_configure else "disabled")
            self.start_button.configure(state="normal" if can_configure else "disabled")
            self.save_button.configure(state="normal" if can_configure else "disabled")
            self.stop_button.configure(state="normal" if running and not self.stopping else "disabled")
            target_exists = bool(self.output.get()) and (Path(self.output.get()) / "AI-ALL.txt").is_file()
            self.open_button.configure(state="normal" if target_exists else "disabled")
        except OSError:
            self.status.set("暂时无法读取后台状态。")
        self.root.after(350, self.refresh)


def _run_gui(settings_path: Path) -> int:
    """启动窗口并在关闭后返回，不干扰独立运行的后台进程。"""
    root = tk.Tk()
    try:
        DesktopWindow(root, settings_path)
    except (OSError, ValueError) as error:
        messagebox.showerror("读取 AI-Plugin 设置失败", str(error), parent=root)
        root.destroy()
        return 2
    root.mainloop()
    return 0


def _worker(output: Path, settings_path: Path, sources: dict[str, Path] | None) -> int:
    """取得当前配置对应的互斥量，并让同步应用定期检查停止事件。"""
    with WorkerControl(settings_path).acquire() as stop_requested:
        if stop_requested is None:
            return 0
        return app.run(output, sources=sources, stop_requested=stop_requested)


def main(argv: list[str] | None = None) -> int:
    """解析启动模式，默认进入图形设置界面。"""
    parser = argparse.ArgumentParser(description="AI-Plugin Windows 桌面启动器")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", type=Path, metavar="OUTPUT", help="持续同步指定目录")
    modes.add_argument("--once", type=Path, metavar="OUTPUT", help="同步一轮后退出")
    modes.add_argument("--mcp", action="store_true", help="读取所选归档并提供本地 MCP 服务")
    modes.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--settings", type=Path, help="指定独立的设置文件位置")
    parser.add_argument("--source", metavar="NAME=PATH", action="append", help="指定独立的来源，可重复")
    args = parser.parse_args(argv)
    settings_path = (args.settings or _default_settings_path()).resolve()
    sources = None
    if args.source:
        sources = {}
        for assignment in args.source:
            name, separator, path = assignment.partition("=")
            if not separator or not name or not path:
                parser.error("--source 应采用 NAME=PATH 格式。")
            sources[name] = Path(path).resolve()
    try:
        if args.mcp:
            settings = _load_settings(settings_path)
            if settings is None:
                raise ValueError("请先在 AI-Plugin 中选择并保存归档文件夹。")
            # STDIO 是客户端与程序间的私有管道。这个模式不打开窗口，也不会启动同步写入器。
            with mcp_streams() as (reader, writer):
                return serve(settings.output, reader, writer)
        if args.once is not None:
            return app.run(args.once.resolve(), once=True, sources=sources)
        if args.watch is not None:
            return _worker(args.watch.resolve(), settings_path, sources)
        if args.scheduled:
            settings = _load_settings(settings_path)
            if settings is None:
                return 2
            return _worker(settings.output, settings_path, sources)
        return _run_gui(settings_path)
    except (OSError, ValueError, RuntimeError) as error:
        if sys.stderr is not None:
            print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
