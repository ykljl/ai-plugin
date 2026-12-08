"""Windows 平台详情窗口。左侧是项目排行，右侧浏览筛选后的会话。"""

from collections import Counter  # 标准库计数器，用于计算各项目的总消息数。
from pathlib import Path, PureWindowsPath  # 标准库路径类型，显示项目目录名及详情路径。
import sqlite3  # 标准库数据库模块，捕获同步事务期间的短暂读取失败。
import tkinter as tk  # 标准库 GUI 模块，用于创建详情窗口及只读正文控件。
from tkinter import ttk  # 标准库 Windows 控件，用于项目列表、筛选和分隔栏。

from .project_catalog import projects_for_platform  # 项目目录读取器，补全没有聊天的项目。
from .conversation_browser import ConversationBrowser, SessionPreview  # 项目归档查询模块。


_ALL_PROJECTS = None
_ALL_MODELS = "所有模型"
_ALL_MONTHS = "所有时间"
_UNKNOWN_MODEL = "未识别模型"
_SORTS = ("最新会话优先", "消息数从高到低", "按模型排列")


class PlatformWindow:
    """持续刷新平台的项目榜和归档索引，按选择读取会话正文。"""

    def __init__(self, root: tk.Tk, output: Path, source: str, platform: str) -> None:
        """打开指定来源的详情窗口，并设好默认的时间排序和筛选条件。"""
        self.browser = ConversationBrowser(output, source)
        self.sessions: tuple[SessionPreview, ...] | None = None
        self.projects: dict[str, str | None] = {}
        self.catalog: dict[str, str] = {}
        self.visible_sessions: dict[str, SessionPreview] = {}
        self.shown: SessionPreview | None = None
        self.failed = False
        self.revision: tuple | None = None
        self.shown_messages: list[dict] = []

        self.window = tk.Toplevel(root)
        self.window.title(f"MemoryHub · {platform}")
        self.window.geometry("1060x680")
        self.window.minsize(760, 480)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)
        ttk.Label(self.window, text=platform, font=("Microsoft YaHei UI", 16)).grid(
            row=0, column=0, sticky="w", padx=16, pady=(12, 8)
        )

        panes = ttk.Panedwindow(self.window, orient="horizontal")
        panes.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        left = ttk.Frame(panes, padding=(2, 0, 8, 0))
        right = ttk.Frame(panes, padding=(8, 0, 2, 0))
        panes.add(left, weight=1)
        panes.add(right, weight=4)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        ttk.Label(left, text="项目 · 按消息数排行").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.project_table = ttk.Treeview(left, columns=("count",), height=8, selectmode="browse")
        self.project_table.heading("#0", text="项目")
        self.project_table.column("#0", width=170, minwidth=115)
        self.project_table.heading("count", text="消息数")
        self.project_table.column("count", width=55, stretch=False, anchor="e")
        self._scrollable_table(left, self.project_table, 1)
        self.project_table.bind("<<TreeviewSelect>>", self._select_project)

        toolbar = ttk.Frame(right)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.model = self._filter(toolbar, "模型", 0, _ALL_MODELS, 19)
        self.month = self._filter(toolbar, "时间", 1, _ALL_MONTHS, 12)
        self.order = self._filter(toolbar, "排序", 2, _SORTS[0], 16)
        self.order.configure(values=_SORTS)

        content = ttk.Panedwindow(right, orient="vertical")
        content.grid(row=2, column=0, sticky="nsew")
        history = ttk.Frame(content)
        reader = ttk.Frame(content)
        content.add(history, weight=2)
        content.add(reader, weight=3)
        history.columnconfigure(0, weight=1)
        history.rowconfigure(0, weight=1)
        reader.columnconfigure(0, weight=1)
        reader.rowconfigure(0, weight=1)

        self.session_table = ttk.Treeview(
            history, columns=("title", "model", "time", "count"), show="headings",
            selectmode="browse", height=8,
        )
        for key, label, width in (
            ("title", "会话", 225), ("model", "模型", 150),
            ("time", "最近消息时间", 133), ("count", "消息数", 55),
        ):
            self.session_table.heading(key, text=label)
            self.session_table.column(key, width=width, minwidth=45, stretch=key == "title",
                                      anchor="e" if key == "count" else "w")
        self._scrollable_table(history, self.session_table, 0)
        self.session_table.bind("<<TreeviewSelect>>", self._show_session)

        self.preview = tk.Text(reader, wrap="word", state="disabled", height=10, padx=10, pady=9)
        self.preview.grid(row=0, column=0, sticky="nsew")
        scroller = ttk.Scrollbar(reader, orient="vertical", command=self.preview.yview)
        scroller.grid(row=0, column=1, sticky="ns")
        self.preview.configure(yscrollcommand=scroller.set)
        self.preview.tag_configure("speaker", font=("Microsoft YaHei UI", 10, "bold"), spacing1=5)
        self.note = tk.StringVar()
        ttk.Label(right, textvariable=self.note, wraplength=680).grid(row=3, column=0, sticky="w", pady=(6, 0))

        self._timer = self.window.after(0, self.refresh)
        self.window.protocol("WM_DELETE_WINDOW", self._close)

    def _scrollable_table(self, panel: ttk.Frame, table: ttk.Treeview, row: int) -> None:
        """将 Treeview 和垂直滚动条并排放入同一行。"""
        table.grid(row=row, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=table.yview)
        scroll.grid(row=row, column=1, sticky="ns")
        table.configure(yscrollcommand=scroll.set)

    def _filter(self, toolbar: ttk.Frame, title: str, column: int, initial: str, width: int) -> ttk.Combobox:
        """生成一个只读下拉筛选框，用户修改选项时更新会话列表。"""
        cell = ttk.Frame(toolbar)
        cell.grid(row=0, column=column, sticky="w", padx=(0, 8))
        ttk.Label(cell, text=title).pack(side="left", padx=(0, 4))
        box = ttk.Combobox(cell, state="readonly", width=width, values=(initial,))
        box.set(initial)
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda _event: self._render_sessions())
        return box

    def _close(self) -> None:
        """关闭详情时取消下次刷新，释放窗口和文本控件。"""
        self.window.after_cancel(self._timer)
        self.window.destroy()

    def refresh(self) -> None:
        """更新后台新增的聊天，临时数据库写锁解除后继续刷新。"""
        try:
            catalog = {project.key: project.name for project in projects_for_platform(self.browser.output, self.browser.source)}
            revision = self.browser.revision()
            if revision != self.revision or self.failed or catalog != self.catalog:
                sessions = self.browser.sessions()
                refresh_rows = sessions != self.sessions or self.failed or catalog != self.catalog
                self.catalog = catalog
                self.revision = revision
                self.failed = False
                if refresh_rows:
                    self.sessions = sessions
                    self._render_projects()
                    self._render_sessions(force_preview=True)
                else:
                    self._show_session(force=True)
        except (OSError, ValueError, RecursionError, sqlite3.Error):
            self.failed = True
            self.note.set("暂时无法读取归档，将自动重试。")
        self._timer = self.window.after(2000, self.refresh)

    def _render_projects(self) -> None:
        """按项目归档的消息总数排名，保留项目路径以区分同名目录。"""
        selection = self.project_table.selection()
        current = self.projects.get(selection[0]) if selection else _ALL_PROJECTS
        self.project_table.delete(*self.project_table.get_children())
        counts: Counter[str] = Counter(dict.fromkeys(self.catalog, 0))
        for session in self.sessions or ():
            counts[session.project] += session.count
        self.projects = {"all": _ALL_PROJECTS}
        self.project_table.insert("", "end", iid="all", text="全部项目", values=(sum(counts.values()),))
        picked = "all"
        rankings = sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))
        for index, (project, count) in enumerate(rankings, 1):
            row = f"project-{index}"
            label = self.catalog.get(project)
            if not label:
                label = (PureWindowsPath(project).name or project) if project else "未识别项目"
            self.projects[row] = project
            self.project_table.insert("", "end", iid=row, text=f"{index}. {label}", values=(count,))
            if project == current:
                picked = row
        self.project_table.selection_set(picked)

    def _select_project(self, _event: tk.Event) -> None:
        """切换项目并显示该项目的可用模型和时间范围。"""
        self._render_sessions()

    def _render_sessions(self, *, force_preview: bool = False) -> None:
        """按选中项目、模型和月份筛选，并应用用户选定的排序。"""
        selected = self.project_table.selection()
        project = self.projects.get(selected[0]) if selected else _ALL_PROJECTS
        sessions = [item for item in self.sessions or () if project is _ALL_PROJECTS or item.project == project]
        models = {model for item in sessions for model in item.models or (_UNKNOWN_MODEL,)}
        months = {item.month for item in sessions}
        for box, options in (
            (self.model, (_ALL_MODELS, *sorted(models, key=str.casefold))),
            (self.month, (_ALL_MONTHS, *sorted(months - {"时间未知"}, reverse=True),
                          *(("时间未知",) if "时间未知" in months else ()))),
        ):
            box.configure(values=options)
            if box.get() not in options:
                box.set(options[0])
        model, month = self.model.get(), self.month.get()
        sessions = [
            item for item in sessions
            if (model == _ALL_MODELS or model in (item.models or (_UNKNOWN_MODEL,)))
            and (month == _ALL_MONTHS or item.month == month)
        ]
        sessions.sort(key=lambda item: (item.latest, item.identifier), reverse=True)
        if self.order.get() == _SORTS[1]:
            sessions.sort(key=lambda item: item.count, reverse=True)
        elif self.order.get() == _SORTS[2]:
            sessions.sort(key=lambda item: (item.models or (_UNKNOWN_MODEL,))[0].casefold())

        selected = self.session_table.selection()
        previous = self.visible_sessions.get(selected[0]) if selected else None
        self.session_table.delete(*self.session_table.get_children())
        self.visible_sessions.clear()
        next_row = ""
        for index, item in enumerate(sessions):
            row = f"session-{index}"
            self.visible_sessions[row] = item
            self.session_table.insert("", "end", iid=row, values=(
                item.title or item.identifier, "、".join(item.models) or _UNKNOWN_MODEL, item.local_time, item.count,
            ))
            if previous and (item.source, item.identifier) == (previous.source, previous.identifier):
                next_row = row
        if sessions:
            self.session_table.selection_set(next_row or "session-0")
        self._show_session(force=force_preview)
        if not self.failed:
            self._update_note(project, sessions)

    def _update_note(self, project: str | None, sessions: list[SessionPreview]) -> None:
        """显示当前筛选的会话数和消息数，空列表给出对应提示。"""
        if self.failed:
            self.note.set("暂时无法读取归档，将自动重试。")
            return
        if not self.sessions:
            self.note.set("此平台还没有聚合聊天。")
        elif sessions:
            prefix = f"{project} · " if project else ""
            self.note.set(f"{prefix}{len(sessions)} 个会话，{sum(item.count for item in sessions)} 条消息")
        else:
            self.note.set("当前筛选下没有会话。")

    def _show_session(self, _event: tk.Event | None = None, *, force: bool = False) -> None:
        """只在选择或归档版本变化时加载正文，并显示用户、助手和时间。"""
        selection = self.session_table.selection()
        item = self.visible_sessions.get(selection[0]) if selection else None
        if item == self.shown and not force:
            return
        try:
            messages = self.browser.messages(item.identifier, item.source) if item else []
        except (OSError, ValueError, RecursionError, sqlite3.Error):
            self.failed = True
            self.note.set("暂时无法读取聊天正文，将自动重试。")
            return
        if self.shown == item and messages == self.shown_messages:
            return
        self.shown = item
        self.shown_messages = messages
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        for message in messages:
            speaker = "你" if message.get("role") == "user" else "AI"
            details = " · ".join(
                value for key in ("model", "created_at") if isinstance(value := message.get(key), str) and value
            )
            self.preview.insert("end", f"{speaker}{' · ' + details if details else ''}\n", "speaker")
            # 一些早期日志含无法显示的孤立代理字符，替换后再交给 Tk。
            body = message["text"].encode("utf-8", "replace").decode("utf-8")
            self.preview.insert("end", f"{body}\n\n")
        self.preview.configure(state="disabled")
