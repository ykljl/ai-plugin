"""读取某个平台的项目、会话索引及聊天正文，不改动归档文件。"""

from collections import defaultdict  # 标准库分组容器，用于恢复纯文本归档的会话。
from contextlib import closing  # 标准库连接清理工具，读取完及时释放 SQLite 句柄。
from dataclasses import dataclass  # 标准库数据类，用于保存会话列表所需的轻量信息。
from datetime import datetime  # 标准库日期时间模块，用于按当前 Windows 时区显示。
import json  # 标准库 JSON 模块，解码已保存的模型列表和聊天正文。
from pathlib import Path  # 标准库路径类型，用于定位同一共享目录。
import sqlite3  # 标准库 SQLite 接口，用于只读取一个平台或会话。

from .archive_setup import read_exported_messages  # 项目归档解析器，支持只有 AI-ALL.txt 的目录。
from .platforms import member_sources  # 项目来源映射，用于按同一平台读取多个入口。
from .source import conversation_title  # 项目显示字段整理函数，压缩多行标题。
from .source_inventory import _state_directory  # 项目归档目录安全检查，拒绝链接跳转。
from .storage import ARCHIVE_NAME, timestamp  # 项目归档名称和统一排序时间。


@dataclass(frozen=True)
class SessionPreview:
    """归档中的一个会话，以来源内的会话编号标识。"""

    identifier: str
    project: str
    title: str
    models: tuple[str, ...]
    latest: str
    count: int
    source: str = ""

    @property
    def local_time(self) -> str:
        """返回本机时间，旧记录没有时间时显示可筛选的未知组。"""
        try:
            return datetime.fromisoformat(self.latest).astimezone().strftime("%Y-%m-%d %H:%M")
        except (ValueError, OSError, OverflowError):
            return "时间未知"

    @property
    def month(self) -> str:
        """从归档时间得出界面筛选使用的年月。"""
        date = self.local_time
        return date[:7] if self.latest and date != "时间未知" else "时间未知"


class ConversationBrowser:
    """为一个平台提供只读会话列表和按需打开正文的接口。"""

    def __init__(self, output: Path, source: str) -> None:
        """固定归档目录和平台，在窗口实例内缓存单文件归档。"""
        self.output = output
        self.source = source
        self.sources = member_sources(source)
        self._parameters = ", ".join("?" for _ in self.sources)
        self._signature: tuple[int, int, int] | None = None
        self._cached: dict[tuple[str, str], list[dict]] = {}

    def revision(self) -> tuple:
        """返回归档文件的版本戳，包含可能存在的 SQLite WAL 以识别正文修改。"""
        state = _state_directory(self.output)
        stamps = []
        for path in (state / "archive.sqlite3", state / "archive.sqlite3-wal", self.output / ARCHIVE_NAME):
            try:
                info = path.lstat()
            except FileNotFoundError:
                stamps.append(None)
            else:
                stamps.append((info.st_ino, info.st_size, info.st_mtime_ns))
        return tuple(stamps)

    def _database(self) -> sqlite3.Connection | None:
        """打开已有数据库，不存在时返回 None 供单文件模式回退。"""
        path = _state_directory(self.output) / "archive.sqlite3"
        if path.is_symlink() or path.is_junction():
            raise OSError("归档数据库必须是普通文件。")
        if not path.is_file():
            return None
        db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.15)
        try:
            db.execute("PRAGMA trusted_schema = OFF")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _text_sessions(self) -> dict[tuple[str, str], list[dict]]:
        """为当前平台还原经过语法检查的旧文本。同一版本只解析一次。"""
        _state_directory(self.output)
        try:
            info = (self.output / ARCHIVE_NAME).stat()
        except FileNotFoundError:
            self._signature = None
            self._cached = {}
        else:
            signature = info.st_ino, info.st_size, info.st_mtime_ns
            if self._signature != signature:
                messages = defaultdict(list)
                for source, identifier, role, date, text in read_exported_messages(self.output):
                    if source in self.sources:
                        messages[source, identifier].append({"role": role, "created_at": date, "text": text})
                self._cached = dict(messages)
                self._signature = signature
        return self._cached

    def sessions(self) -> tuple[SessionPreview, ...]:
        """读取会话元数据，兼容未升级的数据库和只连接文本档案的目录。"""
        db = self._database()
        if db is not None:
            with closing(db):
                details = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'conversation_details' AND type = 'table'"
                ).fetchone()
                # 归档原标题缺失时优先取第一条用户消息，再取正文中的首条消息。
                fallback = """
                    coalesce((SELECT substr(json_extract(item.value, '$.text'), 1, 120)
                              FROM json_each(c.messages) AS item
                              WHERE json_extract(item.value, '$.role') = 'user'
                                AND trim(json_extract(item.value, '$.text')) <> '' LIMIT 1),
                             substr(json_extract(c.messages, '$[0].text'), 1, 120), '')
                """
                fields = f"coalesce(d.project, ''), coalesce(nullif(d.title, ''), {fallback}), coalesce(d.models, '[]')" if details else f"'', {fallback}, '[]'"
                join = "LEFT JOIN conversation_details AS d USING (source, conversation_id)" if details else ""
                rows = db.execute(f"""
                    SELECT c.source, c.conversation_id, {fields}, c.latest, c.message_count
                    FROM conversations AS c {join}
                    WHERE c.source IN ({self._parameters}) AND c.message_count > 0
                    ORDER BY c.latest DESC, c.source, c.conversation_id
                """, self.sources)
                sessions = tuple(
                    SessionPreview(key, project, conversation_title(title) or "未命名会话",
                                   tuple(json.loads(models)), latest, count, origin)
                    for origin, key, project, title, models, latest, count in rows
                )
                if sessions or db.execute("SELECT 1 FROM conversations WHERE message_count > 0 LIMIT 1").fetchone():
                    return sessions
        return tuple(
            SessionPreview(identifier, "",
                           conversation_title(next((m["text"] for m in messages if m["role"] == "user"), messages[0]["text"]))
                           or "未命名会话", (),
                           max(timestamp(message.get("created_at")) for message in messages), len(messages), origin)
            for (origin, identifier), messages in self._text_sessions().items()
        )

    def messages(self, identifier: str, origin: str | None = None) -> list[dict]:
        """按会话编号读取正文。对 SQLite 使用参数化查询，文件或编号无法构造 SQL。"""
        if origin is not None and origin not in self.sources:
            return []
        origins = (origin,) if origin else self.sources
        db = self._database()
        if db is not None:
            with closing(db):
                parameters = ", ".join("?" for _ in origins)
                row = db.execute(
                    f"SELECT messages FROM conversations WHERE source IN ({parameters}) AND conversation_id = ? "
                    "AND message_count > 0 ORDER BY source LIMIT 1",
                    (*origins, identifier),
                ).fetchone()
                if row:
                    return json.loads(row[0])
                if db.execute("SELECT 1 FROM conversations WHERE message_count > 0 LIMIT 1").fetchone():
                    return []
        messages = self._text_sessions()
        return next((messages[name, identifier] for name in origins if (name, identifier) in messages), [])
