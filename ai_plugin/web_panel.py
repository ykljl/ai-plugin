"""MemoryHub 的 Windows WebView2 容器和本地 Python 操作桥接。"""

from dataclasses import asdict  # 标准库数据类序列化工具，将索引转为可传给 JavaScript 的结构。
import os  # 标准库操作系统模块，用系统关联程序打开已选定的归档或风格文件。
from pathlib import Path  # 标准库路径类型，用于定位打包的 HTML、CSS 和脚本。
import secrets  # 标准库安全随机数模块，为应用页面生成一次性脚本许可值。
import sqlite3  # 标准库数据库模块，处理同步时可能出现的短暂事务写锁。
import sys  # 标准库运行时模块，用于区分源码和打包后的资源位置。
from tempfile import TemporaryDirectory  # 标准库临时目录，WebView 缓存按独立窗口隔离。
import subprocess  # 标准库进程模块，启动现有独立同步程序。
from threading import RLock  # 标准库线程锁，串行化来自 WebView 多线程的设置操作。
import time  # 标准库时钟，控制旧版进程退出的等待时间。

from . import app  # 项目同步与索引入口。
from .archive_setup import inspect_folder, prepare_confirmed  # 项目目录验证与已有归档合并入口。
from .conversation_browser import ConversationBrowser  # 项目只读浏览接口。
from .desktop import DesktopSettings, _load_settings, persist_desktop_settings  # 项目两套窗口共用的 Windows 设置。
from .manual_import import ImportBatch, merge_once, preview  # 项目 manual_import 模块，预览并单次合并确认过的来源。
from .project_catalog import projects_for_platform  # 项目目录读取器，提供尚未归档会话的项目。
from .setup_bridge import mcp_client_config  # 项目 MCP 配置生成器。
from .source_inventory import SourceInventory, observed_sources, pending_counts, set_manual_names, sync_state  # 项目平台和账号接口。
from .style_profile import editable_style  # 项目个人风格路径准备工具。
from .win_worker import WorkerControl, application_directory, launch_command, set_login_startup  # 项目后台进程控制。


class PanelApi:
    """桥接固定操作。网页只能访问用户已选择的归档，文件路径由系统选择器确认。"""

    def __init__(self, settings_path: Path) -> None:
        """加载偏好，持有来源缓存、切换锁和本次目录选择的短期确认凭据。"""
        self._settings_path = settings_path
        self._settings = _load_settings(settings_path)
        self._control = WorkerControl(settings_path)
        self._inventory = SourceInventory()
        self._browsers: dict[str, ConversationBrowser] = {}
        self._lock = RLock()
        self._window = None
        self._process: subprocess.Popen | None = None
        self._proposal: tuple[str, Path, bool] | None = None
        self._batch: ImportBatch | None = None

    def _output(self) -> Path:
        """取得已保存的目录，尚未配置时给出可操作的提示。"""
        if self._settings is None:
            raise ValueError("请先选择共享文件夹。")
        return self._settings.output

    def _browser(self, source: str) -> ConversationBrowser:
        """每个平台复用一个读取器，重复刷新时保留单文本归档的缓存。"""
        if source not in self._browsers:
            output = self._output()
            if not any(row.source == source for row in self._inventory.read(output, include_unaggregated=True)):
                raise ValueError("找不到这个聚合来源。")
            self._browsers[source] = ConversationBrowser(output, source)
        return self._browsers[source]

    def snapshot(self) -> dict:
        """提供主界面的同步状态、共享路径、平台账号和聚合会话数。"""
        with self._lock:
            output = self._settings.output if self._settings else None
            rows = self._inventory.read(output, include_unaggregated=True)
            if self._process and self._process.poll() is not None:
                self._process = None
            own_running = self._control.running()
            archive_running = bool(output and (own_running or app.archive_sync_running(output)))
            observed = observed_sources(output) if output and archive_running else set()
            pending = pending_counts(output) if output else {}
            return {
                "output": str(output) if output else "",
                "login": bool(self._settings and self._settings.start_at_login),
                "can_stop": own_running,
                "starting": bool(self._process and not own_running),
                "can_import": bool(output and not archive_running and not self._process),
                "can_index": bool(output and not archive_running and (output / ".ai-plugin" / "archive.sqlite3").is_file()),
                "has_archive": bool(output and (output / "AI-ALL.txt").is_file()),
                "status": sync_state(archive_running, any(row.accounts for row in rows)),
                "sources": [dict(self._source_row(row, observed), pending=pending.get(row.source, 0)) for row in rows],
            }

    def _source_row(self, row, observed: set[str]) -> dict:
        """把统计划分为聚合结果及实时写入状态，并提供可直接编辑的名称。"""
        count = sum(number for _, number in row.accounts)
        accounts = row.manual_names or tuple(name for name, _ in row.accounts if name)
        return {
            "id": row.source, "name": row.platform, "account": "，".join(accounts), "count": count,
            "sync": sync_state(row.source in observed, bool(count)),
        }

    def account(self, source: str, value: str) -> None:
        """保存一个已知来源的账号单元格内容。各平台仅保存显示名称。"""
        with self._lock:
            self._browser(source)
            set_manual_names(self._output(), source, value)

    def browse(self, source: str) -> list[dict]:
        """返回项目、模型、时间和消息数。正文由单独的方法分页读取。"""
        with self._lock:
            return [
                {**asdict(row), "month": row.month, "time": row.local_time}
                for row in self._browser(source).sessions()
            ]

    def projects(self, source: str) -> list[dict]:
        """列出平台已知项目，避免缺省为仅显示有会话的工作区。"""
        with self._lock:
            self._browser(source)
            return [asdict(project) for project in projects_for_platform(self._output(), source)]

    def messages(self, source: str, identifier: str, offset: int, origin: str | None = None) -> dict:
        """读取选中会话的一页只读正文，减少长会话占用的窗口进程内存。"""
        if type(offset) is not int or offset < 0:
            raise ValueError("无效的消息页。")
        with self._lock:
            rows = self._browser(source).messages(identifier, origin)
            return {"total": len(rows), "items": rows[offset:offset + 60]}

    def _preview_import(self, mode: str) -> dict | None:
        """通过本机目录选择器限定 ChatGPT 访问范围。临时凭据同时绑定输出和本次预览。"""
        import webview  # 第三方 pywebview 包，提供 Windows 原生目录选择器。

        output = self._output()
        if self._control.running() or app.archive_sync_running(output):
            raise ValueError("请先停止后台同步，再进行单次导入。")
        export = None
        if mode == "chatgpt":
            paths = self._window.create_file_dialog(webview.FileDialog.FOLDER)
            if not paths:
                return None
            export = Path(paths[0])
        batch = preview(output, export)
        token = secrets.token_urlsafe(24)
        self._batch = batch
        self._proposal = token, output, False
        origin = str(export) if export else "本机 Codex 和 Google Antigravity"
        return {
            "token": token, "path": f"{origin} → {output}", "title": "确认单向导入",
            "prompt": batch.summary() + "备份已有归档并合并可见文字？重复消息将去重，后台同步保持停止。",
        }

    def cancel(self, token: str) -> None:
        """用户取消时释放预览正文，同时作废本次凭据。"""
        with self._lock:
            if self._proposal and self._proposal[0] == token:
                self._proposal = self._batch = None

    def propose(self, mode: str) -> dict | None:
        """使用系统文件夹选择器或已有路径检查归档，生成一次性确认信息。"""
        import webview  # 第三方 pywebview 包，用于打开原生文件夹选择器。
        if mode not in ("select", "connect", "start", "chatgpt", "local"):
            raise ValueError("未知的文件夹操作。")
        with self._lock:
            self._proposal = self._batch = None
            if mode in ("chatgpt", "local"):
                return self._preview_import(mode)
            current = self._settings.output if self._settings else None
            if mode == "start" and current:
                output = current
            else:
                paths = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=str(current) if current else "")
                if not paths:
                    return None
                output = Path(paths[0])
            output = output.resolve(strict=True)
            app.validate_destination(output)
            inspection = inspect_folder(output)
            existing = inspection.kind in ("current", "legacy")
            if inspection.kind == "unrecognized" or (mode == "connect" and not existing):
                raise ValueError("所选目录没有可用的共享归档。")
            start = mode != "connect"
            token = secrets.token_urlsafe(24)
            self._proposal = token, output, start
            if not start:
                prompt = "连接此归档以浏览历史，并停止独立同步。"
            elif existing:
                prompt = f"已有 {inspection.conversations} 个会话和 {inspection.messages} 条消息。导入本机新增记录并开始同步？"
            else:
                prompt = "此目录尚无归档。导入本机可读取的记录并开始同步？"
            return {"token": token, "path": str(output), "prompt": prompt}

    def _start_worker(self) -> None:
        """以现有 Windows 后台入口启动独立同步进程。"""
        self._process = subprocess.Popen(
            launch_command("--scheduled", "--settings", str(self._settings_path)),
            cwd=application_directory(), creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def _stop_worker(self) -> bool:
        """请求旧进程安全停止，并在有限时间内确认不再占用配置。"""
        was_running = self._control.running() or (self._process is not None and self._process.poll() is None)
        deadline = time.monotonic() + 12
        stop_sent = False
        while time.monotonic() < deadline:
            running = self._control.running()
            alive = self._process is not None and self._process.poll() is None
            if not running and not alive:
                self._process = None
                return bool(was_running)
            if running and not stop_sent:
                stop_sent = self._control.request_stop()
            time.sleep(0.1)
        raise TimeoutError("当前同步尚未停止，共享目录仍沿用原设置。")

    def confirm(self, token: str, login: bool) -> str:
        """消费匹配确认凭据，合并现有归档并切换配置。启动出错时尝试恢复原设置。"""
        with self._lock:
            if not self._proposal or self._proposal[0] != token or type(login) is not bool:
                raise ValueError("目录确认已过期，请重新选择。")
            _, output, start = self._proposal
            self._proposal = None
            if self._batch is not None:
                batch, self._batch = self._batch, None
                if self._output() != output or self._control.running():
                    raise ValueError("归档位置或同步状态已变更，请重新预览。")
                conversations, messages = merge_once(output, batch)
                self._browsers.clear()
                return f"已合并，新增 {conversations} 个会话、{messages} 条消息。后台同步保持停止。"
            previous = self._settings
            if start and previous and previous.output == output and self._control.running():
                return "此目录正在实时同步。"
            if start:
                prepare_confirmed(output)
            was_running = self._stop_worker()
            saved = False
            try:
                selection = DesktopSettings(output, login if start else False)
                persist_desktop_settings(self._settings_path, selection, previous)
                saved = True
                self._settings = selection
                self._browsers.clear()
                if start:
                    self._start_worker()
            except (OSError, subprocess.SubprocessError):
                if saved and previous:
                    persist_desktop_settings(self._settings_path, previous, selection)
                    self._settings = previous
                elif saved:
                    if selection.start_at_login:
                        set_login_startup(self._settings_path, False)
                    self._settings_path.unlink(missing_ok=True)
                    self._settings = None
                if was_running and previous:
                    self._start_worker()
                raise
            return "正在启动后台同步。" if start else "已连接共享归档。"

    def action(self, name: str) -> str:
        """处理固定操作，避免向前端暴露任意文件路径、进程命令或 SQL。"""
        with self._lock:
            if name == "stop":
                self._stop_worker()
                return "同步已停止。"
            output = self._output()
            if name == "index":
                updated = app.refresh_archive_index(output)
                return f"索引更新完成，更新 {updated} 个会话。"
            if name == "mcp":
                # 由浏览器的剪贴板动作写入 JSON，Python 只返回本机配置内容。
                return mcp_client_config(self._settings_path)
            if name == "archive":
                target = output / "AI-ALL.txt"
                if not target.is_file() or target.is_symlink() or target.is_junction():
                    raise ValueError("当前没有可打开的归档文件。")
            elif name == "style":
                target = editable_style(output)
            else:
                raise ValueError("未知的桌面操作。")
            os.startfile(target)
            return "已打开。"


def panel_document() -> str:
    """将静态资源嵌入一次性页面，避免启动 HTTP 服务或加载外部脚本。"""
    assets = Path(__file__).with_name("web")
    template = (assets / "panel.html").read_text(encoding="utf-8")
    styles = (assets / "panel.css").read_text(encoding="utf-8")
    script = (assets / "panel.js").read_text(encoding="utf-8")
    return (template.replace("@@NONCE@@", secrets.token_urlsafe(24))
            .replace("@@STYLES@@", styles).replace("@@SCRIPT@@", script))


def _start_view(webview) -> None:
    """在应用所在盘创建独立缓存；安装位置只读时使用 Windows 默认缓存。"""
    root = application_directory() / ".memoryhub-webview" if getattr(sys, "frozen", False) else application_directory() / ".build"
    try:
        if root.is_symlink() or root.is_junction():
            raise OSError("WebView 缓存必须是普通目录。")
        root.mkdir(exist_ok=True)
        temporary = TemporaryDirectory(prefix="webview-", dir=root, ignore_cleanup_errors=True)
    except OSError:
        webview.start(gui="edgechromium", debug=False, http_server=False)
    else:
        with temporary as directory:
            webview.start(gui="edgechromium", debug=False, http_server=False, storage_path=directory)


def run_web_panel(settings_path: Path, *, choose_folder: bool = False) -> bool:
    """启动本地 Edge WebView2。组件缺失时返回 False，让调用方打开兼容窗口。"""
    try:
        import webview  # 第三方 pywebview 包，承载 Windows WebView2 和本地 Python 桥接。
        from webview.platforms.winforms import renderer  # 第三方 Windows 渲染器标识，排除旧 MSHTML。
        if renderer != "edgechromium":
            return False
        api = PanelApi(settings_path)
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
        window = webview.create_window(
            "MemoryHub", html=panel_document(), js_api=api, width=1240, height=820,
            min_size=(720, 540), background_color="#0f172a",
        )
        api._window = window
        if choose_folder:
            window.events.loaded += lambda: window.evaluate_js("window.memoryHubOpenSetup?.()")
        _start_view(webview)
        return True
    except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error):
        return False
