"""Windows 首次设置界面与后台同步入口。"""

import argparse  # 标准库命令行工具，用于选择图形界面、前台运行和定时启动模式。
from dataclasses import dataclass  # 标准库数据类，用于保存用户选择的文件夹和启动选项。
import json  # 标准库 JSON 工具，将本地设置保存为可读文件。
import os  # 标准库操作系统工具，用于定位本地用户设置目录和同步文件写入。
from pathlib import Path  # 标准库路径类型，用于处理 Windows 目录和 Unicode 文件名。
import sqlite3  # 标准库 SQLite 接口，用于报告归档检查或导入失败。
import subprocess  # 标准库进程工具，用于在独立后台进程中执行同步。
import sys  # 标准库运行时工具，用于判断源码模式下是否能输出错误。
import tempfile  # 标准库临时文件工具，用于原子更新本地设置文件。
import time  # 标准库单调时钟，为后台进程正常停止设置等待上限。
import tkinter as tk  # 标准库 GUI 模块，用于呈现目录选择和同步状态。
from tkinter import filedialog, messagebox, ttk  # 标准库界面组件，提供原生目录对话框和控件。

from . import app  # 项目同步模块，负责读取来源并持续生成 AI-ALL.txt。
from .archive_setup import LegacySyncActiveError, inspect_folder, prepare_confirmed  # 项目归档设置模块，用于检查、迁移和识别旧同步任务。
from .browser_window import PlatformWindow  # 项目浏览窗口，打开单个平台已聚合的项目和会话。
from .mcp import serve  # 项目 MCP 服务，向其他 AI 提供只读的共享记忆搜索。
from .setup_bridge import folder_setup_opener, mcp_client_config, register_desktop  # 项目桥接模块，提供设置入口和客户端配置。
from .source_inventory import SourceInventory, SourceSummary, observed_sources, set_manual_names, sync_state  # 项目来源统计模块，读取会话数和账号标注。
from .stdio import mcp_streams  # 项目 Windows 管道适配，将客户端提供的管道作为 UTF-8 流。
from .style_profile import editable_style  # 项目风格档案模块，在选定目录打开偏好文件。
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
    # 沿用原有设置路径，与升级前的同步进程和登录任务共享同一份设置。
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
        raise ValueError("无法识别 MemoryHub 设置文件。")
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


def persist_desktop_settings(path: Path, settings: DesktopSettings, previous: DesktopSettings | None) -> None:
    """同步更新设置和 Windows 登录任务，保存失败时恢复原登录状态。"""
    was_enabled = bool(previous and previous.start_at_login)
    path.parent.mkdir(parents=True, exist_ok=True)
    if settings.start_at_login or was_enabled:
        set_login_startup(path, settings.start_at_login)
    try:
        _save_settings(path, settings)
    except OSError:
        if was_enabled != settings.start_at_login:
            set_login_startup(path, was_enabled)
        raise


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
        self.switching = False
        self.status = tk.StringVar(value="请选择共享文件夹。")
        self.output = tk.StringVar(value=str(self.settings.output) if self.settings else "")
        self.auto_start = tk.BooleanVar(value=self.settings.start_at_login if self.settings else False)

        self.inventory = SourceInventory()
        self.source_rows: dict[str, SourceSummary] = {}
        self.inventory_view: tuple[Path | None, tuple[SourceSummary, ...], frozenset[str], str] | None = None
        self.sync_indicator = tk.StringVar(value="记忆同步状态：未同步")
        self.account_editor: ttk.Entry | None = None
        self.platform_windows: dict[tuple[Path, str], PlatformWindow] = {}

        root.title("MemoryHub · 共享文件夹")
        root.minsize(640, 500)
        panel = ttk.Frame(root, padding=22)
        panel.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="聊天归档", font=("Microsoft YaHei UI", 18)).grid(columnspan=2, sticky="w")
        ttk.Label(panel, text="共享文件夹").grid(row=1, column=0, sticky="w", pady=(16, 4))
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
        self.save_button = ttk.Button(buttons, text="仅连接已有归档", command=self.connect_existing)
        self.save_button.grid(row=0, column=3, padx=(8, 0))
        ttk.Button(panel, text="复制 MCP 配置", command=self.copy_mcp_config).grid(
            row=5, column=0, sticky="w", pady=(0, 10)
        )
        ttk.Button(panel, text="编辑风格档案", command=self.open_style).grid(
            row=5, column=1, sticky="e", pady=(0, 10)
        )
        status_panel = ttk.Frame(panel)
        status_panel.grid(row=6, column=0, columnspan=2, sticky="ew")
        ttk.Label(status_panel, textvariable=self.sync_indicator).pack(anchor="w")
        ttk.Label(status_panel, textvariable=self.status, wraplength=550).pack(anchor="w", pady=(2, 0))
        self._build_sources(panel)
        self.refresh()
        self.refresh_sources()

    def _build_sources(self, panel: ttk.Frame) -> None:
        """装配来源列表。单元格双击分别用于填写账号和打开平台详情。"""
        sources = ttk.LabelFrame(panel, text="聊天记忆聚合来源", padding=10)
        sources.grid(row=7, column=0, columnspan=2, sticky="nsew", pady=(14, 0))
        panel.rowconfigure(7, weight=1)
        sources.columnconfigure(0, weight=1)
        sources.rowconfigure(0, weight=1)
        self.source_table = ttk.Treeview(
            sources, columns=("platform", "account", "count", "aggregation", "sync"),
            show="headings", selectmode="browse", height=7,
        )
        for column, title, width in (
            ("platform", "平台", 157),
            ("account", "账号", 116),
            ("count", "会话数", 67),
            ("aggregation", "聚合状态", 85),
            ("sync", "同步状态", 107),
        ):
            self.source_table.heading(column, text=title)
            self.source_table.column(column, width=width, anchor="center" if column == "count" else "w")
        self.source_table.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(sources, orient="vertical", command=self.source_table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.source_table.configure(yscrollcommand=scrollbar.set)
        self.source_table.bind("<Double-1>", self._activate_source)
        self.source_table.bind("<Return>", self._open_selected_source)
        self.source_table.bind("<F2>", self._edit_selected_account)

        self.source_status = tk.StringVar()
        ttk.Label(sources, textvariable=self.source_status, wraplength=550).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

    def _refresh_source_rows(self) -> None:
        """刷新来源与状态。编辑期间保留单元格及焦点，完成后再重绘。"""
        if self.account_editor is not None:
            return
        output = self.settings.output if self.settings else None
        observed: set[str] = set()
        running = False
        note = "双击账号填写，按 Enter 保存。双击平台查看项目和聊天。"
        try:
            summaries = self.inventory.read(output, include_unaggregated=True)
            if output:
                running = self.control.running() or app.archive_sync_running(output)
                if running:
                    observed = observed_sources(output)
        except (OSError, ValueError, RecursionError, sqlite3.Error):
            summaries = self.inventory_view[1] if self.inventory_view and self.inventory_view[0] == output else ()
            note = "暂时无法读取来源或同步状态，将自动重试。"
        self.sync_indicator.set(f"记忆同步状态：{sync_state(running, any(item.accounts for item in summaries))}")
        view = (output, summaries, frozenset(observed), note)
        if view == self.inventory_view:
            return
        selection = self.source_table.selection()
        scroll = self.source_table.yview()[0]
        self.source_table.delete(*self.source_table.get_children())
        self.source_rows.clear()
        for summary in summaries:
            count = sum(count for _, count in summary.accounts)
            accounts = summary.manual_names or tuple(name for name, _ in summary.accounts if name)
            self.source_table.insert("", "end", iid=summary.source, values=(
                summary.platform, "，".join(accounts) or "未填写", count,
                "已聚合" if count else "未聚合", sync_state(summary.source in observed, bool(count)),
            ))
            self.source_rows[summary.source] = summary
        if self.inventory_view and self.inventory_view[0] == output:
            if selection and self.source_table.exists(selection[0]):
                self.source_table.selection_set(selection[0])
            self.source_table.yview_moveto(scroll)
        self.source_status.set(note)
        self.inventory_view = view

    def refresh_sources(self) -> None:
        """定期刷新来源列表及各项同步状态。"""
        self._refresh_source_rows()
        self.root.after(1500, self.refresh_sources)

    def _activate_source(self, event: tk.Event) -> str | None:
        """根据双击的列执行对应操作，表头或空白区保留默认行为。"""
        row = self.source_table.identify_row(event.y)
        column = self.source_table.identify_column(event.x)
        if row not in self.source_rows:
            return None
        self.source_table.selection_set(row)
        if column == "#2":
            self._edit_account(row)
        else:
            self._open_source(row)
        return "break"

    def _open_selected_source(self, _event: tk.Event) -> str:
        """在键盘按 Enter 时打开已选中的来源。"""
        if self.source_table.selection():
            self._open_source(self.source_table.selection()[0])
        return "break"

    def _edit_selected_account(self, _event: tk.Event) -> str:
        """在键盘按 F2 时进入已选中行的账号单元格。"""
        if self.source_table.selection():
            self._edit_account(self.source_table.selection()[0])
        return "break"

    def _open_source(self, row: str) -> None:
        """固定共享目录和平台，打开或激活已经存在的详情窗口。"""
        if self.settings is None:
            self.source_status.set("选择共享文件夹后即可查看平台的聊天。")
            return
        key = (self.settings.output, row)
        existing = self.platform_windows.get(key)
        if existing and existing.window.winfo_exists():
            existing.window.deiconify()
            existing.window.lift()
            return
        self.platform_windows[key] = PlatformWindow(self.root, *key, self.source_rows[row].platform)

    def _edit_account(self, row: str) -> None:
        """把账号格替换为输入框。Enter 保存，Esc 或点击其他位置取消。"""
        if self.settings is None:
            self.source_status.set("选择共享文件夹后即可填写账号。")
            return
        if self.account_editor is not None:
            return
        self.source_table.see(row)
        area = self.source_table.bbox(row, "account")
        if not area:
            return
        output = self.settings.output
        summary = self.source_rows[row]
        names = summary.manual_names or tuple(name for name, _ in summary.accounts if name)
        x, y, width, height = area
        editor = ttk.Entry(self.source_table)
        editor.place(x=x, y=y, width=width, height=height)
        self.account_editor = editor
        editor.insert(0, "，".join(names))
        editor.selection_range(0, "end")
        editor.focus_set()

        def close_editor(_event: tk.Event | None = None) -> str:
            """退出编辑并恢复普通单元格，防止失焦事件重复调用。"""
            if self.account_editor is editor:
                self.account_editor = None
                editor.destroy()
            return "break"

        def save(_event: tk.Event) -> str:
            """提交当前目录的账号名称。不同平台可分别保存，也可清空自填内容。"""
            if self.settings is None or self.settings.output != output:
                return close_editor()
            try:
                set_manual_names(output, row, editor.get())
            except (OSError, ValueError, RecursionError) as error:
                self.source_status.set(f"无法保存账号：{error}")
                return "break"
            close_editor()
            self.source_table.focus_set()
            self._refresh_source_rows()
            self.source_status.set("账号已保存。双击平台可以查看项目和聊天。")
            return "break"

        self.source_status.set("填写账号名称，多个账号用逗号分隔。按 Enter 保存，按 Esc 取消。")
        editor.bind("<Return>", save)
        editor.bind("<Escape>", close_editor)
        editor.bind("<FocusOut>", close_editor)

    def choose_output(self) -> None:
        """选择目录并从中检查已有归档，在用户确认后再切换同步。"""
        if self.switching or self.stopping:
            return
        selected = self._select_folder("选择共享文件夹")
        if selected:
            self._confirm_start(Path(selected))

    def _select_folder(self, title: str) -> str:
        """打开 Windows 文件夹选择器，取消时返回空字符串。"""
        return filedialog.askdirectory(
            parent=self.root,
            title=title,
            initialdir=self.output.get() or str(Path.home()),
            mustexist=True,
        )

    def _confirm_start(self, candidate: Path) -> None:
        """检查目标目录，按现有记录给出确认提示，再准备正式同步。"""
        try:
            output = candidate.resolve(strict=True)
            app.validate_destination(output)
            inspection = inspect_folder(output)
            if inspection.kind == "unrecognized":
                raise ValueError("此文件夹的同名归档无法识别。请选择另一个文件夹。")
            if inspection.kind == "empty":
                title = "导入聊天记录"
                prompt = "此文件夹还没有共享聊天记录。\n\n是否导入本机可读取的聊天记录，并在此处开始同步？"
            else:
                title = "合并聊天记录"
                prompt = (
                    f"检测到已有归档，共 {inspection.conversations} 个会话、{inspection.messages} 条消息。\n\n"
                    "是否导入本机可读取的聊天记录，合并到此文件夹并开始同步？"
                )
            if self.settings and self.settings.output != output and self.control.running():
                prompt += "\n\n确认后会把当前同步切换到此文件夹。"
            if not messagebox.askyesno(title, f"{output}\n\n{prompt}", default=messagebox.NO, parent=self.root):
                return
            if self.settings and self.settings.output == output and self.control.running():
                self.status.set("此文件夹正在同步。")
                return
            try:
                prepare_confirmed(output)
            except LegacySyncActiveError:
                self._confirm_existing(
                    output,
                    "这个文件夹已有旧同步任务在更新。是否连接该归档，让共享记忆随原任务更新？",
                )
                return
            self._switch_to(DesktopSettings(output, self.auto_start.get()), start_sync=True)
        except (OSError, ValueError, sqlite3.Error) as error:
            messagebox.showerror("无法设置共享文件夹", str(error), parent=self.root)

    def connect_existing(self) -> None:
        """让用户选择一个可读取的归档并确认仅连接它。"""
        if self.switching or self.stopping:
            return
        selected = self._select_folder("选择已有归档的文件夹")
        if not selected:
            return
        try:
            output = Path(selected).resolve(strict=True)
            app.validate_destination(output)
            if inspect_folder(output).kind not in ("current", "legacy"):
                raise ValueError("此文件夹没有可识别的共享归档。请使用「选择…」导入记录并开始同步。")
            self._confirm_existing(output, "是否把此归档设为共享记忆？")
        except (OSError, ValueError, sqlite3.Error) as error:
            messagebox.showerror("无法连接归档", str(error), parent=self.root)

    def _confirm_existing(self, output: Path, prompt: str) -> None:
        """在用户同意后连接已有归档，此模式关闭本程序的登录同步。"""
        if self.control.running():
            prompt += "\n\n确认后会停止 MemoryHub 当前的同步。"
        if messagebox.askyesno("仅连接已有归档", f"{output}\n\n{prompt}", default=messagebox.NO, parent=self.root):
            self._switch_to(DesktopSettings(output), start_sync=False)

    def _persist_settings(self, settings: DesktopSettings) -> None:
        """保存配置和登录启动选项，文件保存失败时恢复原来的登录选项。"""
        persist_desktop_settings(self.settings_path, settings, self.settings)
        self.settings = settings

    def _launch_worker(self) -> None:
        """从已保存的配置启动后台进程，关闭窗口不会停止同步。"""
        self.process = subprocess.Popen(
            launch_command("--scheduled", "--settings", str(self.settings_path)),
            cwd=application_directory(),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def _switch_to(self, settings: DesktopSettings, *, start_sync: bool) -> None:
        """用户确认后等待旧进程退出，再保存新共享目录并选择启动模式。"""
        if not self.control.running() and (self.process is None or self.process.poll() is not None):
            self._apply_selection(settings, start_sync=start_sync, was_running=False)
            return
        self.switching = True
        self.status.set("正在等待当前同步完成，随后切换共享文件夹…")
        deadline = time.monotonic() + 12
        stop_sent = False

        def wait_for_previous_worker() -> None:
            """用 Tk 定时回调等待旧进程完成写入，避免卡住窗口。"""
            nonlocal stop_sent
            try:
                running = self.control.running()
                process_alive = self.process is not None and self.process.poll() is None
                if not running and not process_alive:
                    self.switching = False
                    self._apply_selection(settings, start_sync=start_sync, was_running=True)
                    return
                if time.monotonic() >= deadline:
                    raise TimeoutError("当前同步尚未停止，共享文件夹设置仍使用原目录。")
                if running and not stop_sent:
                    stop_sent = self.control.request_stop()
                self.root.after(100, wait_for_previous_worker)
            except OSError as error:
                self.switching = False
                self.status.set("共享文件夹切换失败。")
                messagebox.showerror("共享文件夹切换失败", str(error), parent=self.root)

        wait_for_previous_worker()

    def _apply_selection(self, settings: DesktopSettings, *, start_sync: bool, was_running: bool) -> None:
        """应用新选择，后台无法启动时尽量恢复并重新启动原配置。"""
        previous = self.settings
        saved = False
        try:
            self._persist_settings(settings)
            saved = True
            if start_sync:
                self._launch_worker()
            self.output.set(str(settings.output))
            self.auto_start.set(settings.start_at_login)
            self.status.set("正在启动后台同步…" if start_sync else "已连接共享归档，可在插件中查阅。")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            try:
                if saved:
                    if previous is not None:
                        self._persist_settings(previous)
                    else:
                        if settings.start_at_login:
                            set_login_startup(self.settings_path, False)
                        self.settings_path.unlink(missing_ok=True)
                        self.settings = None
                if was_running and previous is not None:
                    self._launch_worker()
            except (OSError, ValueError, subprocess.SubprocessError):
                self.status.set("无法恢复原同步，请检查共享文件夹设置。")
            else:
                self.status.set("共享文件夹设置未切换。")
            messagebox.showerror("共享文件夹设置失败", str(error), parent=self.root)

    def start(self) -> None:
        """对当前目录执行同一套导入确认，或在首次使用时打开选择器。"""
        if self.switching or self.stopping:
            return
        if self.output.get():
            self._confirm_start(Path(self.output.get()))
        else:
            self.choose_output()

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

    def open_style(self) -> None:
        """打开共享目录内的风格文件，由用户编辑和确认其中的偏好。"""
        if self.settings is None or self.switching:
            messagebox.showinfo("风格档案", "请先确认共享文件夹。", parent=self.root)
            return
        try:
            os.startfile(editable_style(self.settings.output))
        except (OSError, ValueError) as error:
            messagebox.showerror("打开风格档案失败", str(error), parent=self.root)

    def copy_mcp_config(self) -> None:
        """生成指向当前程序和配置的 JSON，供其他 AI 客户端粘贴。"""
        if self.settings is None:
            messagebox.showinfo("MCP 配置", "请先选择共享文件夹并确认同步或连接。", parent=self.root)
            return
        try:
            configuration = mcp_client_config(self.settings_path)
            self.root.clipboard_clear()
            self.root.clipboard_append(configuration)
        except (OSError, tk.TclError) as error:
            messagebox.showerror("复制配置失败", str(error), parent=self.root)
            return
        messagebox.showinfo("MCP 配置", "已复制本地 MCP 配置。请粘贴到 AI 客户端的 MCP 设置。", parent=self.root)

    def refresh(self) -> None:
        """更新按钮和后台状态。等待系统事件时，将控制权还给 Tk 事件循环。"""
        try:
            running = self.control.running()
            starting = not running and self.process is not None and self.process.poll() is None
            if running and not self.stopping and not self.switching:
                self.status.set("同步正在运行。关闭本窗口后，后台会继续写入 AI-ALL.txt。")
            elif self.stopping and not running:
                self.stopping = False
                self.status.set("后台同步已停止。")
            if self.process is not None and self.process.poll() is not None:
                if self.process.returncode and not self.stopping and not self.switching:
                    self.status.set("后台进程已退出。请检查归档目录是否可写，再重新启动。")
                self.process = None
            can_choose = not starting and not self.stopping and not self.switching
            can_configure = can_choose and not running
            self.choose_button.configure(state="normal" if can_choose else "disabled")
            self.login_check.configure(state="normal" if can_configure else "disabled")
            self.start_button.configure(state="normal" if can_configure else "disabled")
            self.save_button.configure(state="normal" if can_choose else "disabled")
            self.stop_button.configure(state="normal" if running and not self.stopping and not self.switching else "disabled")
            target_exists = bool(self.output.get()) and (Path(self.output.get()) / "AI-ALL.txt").is_file()
            self.open_button.configure(state="normal" if target_exists else "disabled")
        except OSError:
            self.status.set("暂时无法读取后台状态。")
        self.root.after(350, self.refresh)


def _run_gui(settings_path: Path, *, choose_folder: bool = False) -> int:
    """启动窗口并在关闭后返回，不干扰独立运行的后台进程。"""
    root = tk.Tk()
    try:
        window = DesktopWindow(root, settings_path)
    except (OSError, ValueError) as error:
        messagebox.showerror("读取 MemoryHub 设置失败", str(error), parent=root)
        root.destroy()
        return 2
    if choose_folder:
        root.after_idle(window.choose_output)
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
    parser = argparse.ArgumentParser(description="MemoryHub Windows 桌面启动器")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", type=Path, metavar="OUTPUT", help="持续同步指定目录")
    modes.add_argument("--refresh-index", type=Path, metavar="OUTPUT", help="补录已有归档的项目和模型索引")
    modes.add_argument("--once", type=Path, metavar="OUTPUT", help="同步一轮后退出")
    modes.add_argument("--mcp", action="store_true", help="读取所选归档并提供本地 MCP 服务")
    modes.add_argument("--setup", action="store_true", help="打开共享文件夹选择器")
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
            def selected_output() -> Path | None:
                """读取最后一次经过用户确认的设置，未设置时仍然提供设置入口。"""
                settings = _load_settings(settings_path)
                return settings.output if settings is not None else None

            # 未点击设置按钮时只启动 MCP。目录改变后，同一个 MCP 连接也会读到新路径。
            with mcp_streams() as (reader, writer):
                return serve(None, reader, writer, open_setup=folder_setup_opener(settings_path),
                             current_output=selected_output)
        if args.refresh_index is not None:
            updated = app.refresh_archive_index(args.refresh_index, sources)
            if sys.stdout is not None:
                print(f"索引已更新：{updated} 个会话。")
            return 0
        if args.once is not None:
            return app.run(args.once.resolve(), once=True, sources=sources)
        if args.watch is not None:
            return _worker(args.watch.resolve(), settings_path, sources)
        if args.scheduled:
            settings = _load_settings(settings_path)
            if settings is None:
                return 2
            return _worker(settings.output, settings_path, sources)
        register_desktop(settings_path)
        if os.name == "nt":
            from .web_panel import run_web_panel  # 项目 WebView2 入口，仅图形模式加载。
            if run_web_panel(settings_path, choose_folder=args.setup):
                return 0
        return _run_gui(settings_path, choose_folder=args.setup)
    except (OSError, ValueError, RuntimeError) as error:
        if sys.stderr is not None:
            print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
