"""在本机保存会话快照，并把多个来源写入一份独立的 UTF-8 文本。"""

from collections import Counter  # 标准库计数器，统计每个来源的归档会话数。
from collections.abc import Iterable, Iterator  # 标准库迭代接口，用于流式写入。
from datetime import UTC, datetime  # 标准库时间类型，统一时间格式以便排序。
from difflib import SequenceMatcher  # 标准库序列比对工具，定位历史记录和新快照之间的重叠段。
import json  # 标准库 JSON 模块，序列化一份会话的文本消息。
import os  # 标准库系统模块，把完整临时文件刷新到磁盘。
from pathlib import Path  # 标准库路径类型，定位归档目标和临时文件。
import sqlite3  # 标准库数据库模块，在本机按会话保存快照。
from tempfile import NamedTemporaryFile  # 标准库临时文件工厂，生成独立的临时路径。

from .source import Transcript, conversation_title, metadata_label  # 项目会话数据类型，各读取器返回同一种结构。
from .style_profile import ARCHIVE_HEADER, STYLE_END, STYLE_START, read_style  # 项目风格档案及其便携格式。


ARCHIVE_NAME = "AI-ALL.txt"
SOURCE_LABELS = {
    "chatgpt": "ChatGPT",
    "antigravity": "Google Antigravity",
    "antigravity-ide": "Google Antigravity IDE",
    "antigravity-cli": "Google Antigravity CLI",
    "codex": "OpenAI Codex",
    "claude-code": "Claude Code",
    "gemini-cli": "Gemini CLI",
}
_ROLES = {"user": "User", "assistant": "Assistant"}


def atomic_write(path: Path, blocks: Iterable[bytes]) -> None:
    """按块写入同目录临时文件，并在完整写入后原子替换 path。"""
    if path.is_symlink() or path.is_junction():
        raise OSError("不允许把归档目标指向链接。")
    temporary_path = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            for block in blocks:
                temporary.write(block)
            temporary.flush()
            os.fsync(temporary.fileno())
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def timestamp(value: object) -> str:
    """把带时区的时间文本转换为 UTC，未知时间返回空字符串。"""
    if not isinstance(value, str):
        return ""
    try:
        date = datetime.fromisoformat(value)
        return date.astimezone(UTC).isoformat(timespec="seconds") if date.tzinfo else ""
    except (ValueError, OverflowError):
        return ""


def _label(source: str) -> str:
    """把内置来源代码转换成名称，外部连接器保留它声明的来源。"""
    return SOURCE_LABELS.get(source, source.removeprefix("inbox:"))


def _encode(text: str) -> bytes:
    """编码为有效的 UTF-8，用可见的转义表示无法直接编码的控制字符。"""
    return text.replace("\x00", r"\u0000").encode("utf-8", errors="backslashreplace")


def _message_keys(messages: list[dict]) -> list[tuple]:
    """为每条消息生成匹配键，多次出现的相同消息靠各自的出现次序区分。"""
    occurrences = Counter()
    keys = []
    for message in messages:
        # 老版本的文本导出把换行和时间统一过，因此比对时采用同一规范。
        text = message["text"].replace("\r\n", "\n").replace("\r", "\n")
        identity = (message["role"], text, timestamp(message.get("created_at")))
        occurrences[identity] += 1
        keys.append((*identity, occurrences[identity]))
    return keys


def _merge_messages(history: list[dict], snapshot: list[dict]) -> list[dict]:
    """保留快照中的完整消息及顺序，同时保留其中缺少的已导入历史。"""
    historical_keys = _message_keys(history)
    snapshot_keys = _message_keys(snapshot)
    observed = set(snapshot_keys)
    merged = []
    # 对齐重叠段，尽量把旧消息插在原有位置。即使客户端重排了消息，
    # 全局的出现次序键仍能防止把快照里已有的消息再插入一次。
    alignment = SequenceMatcher(None, historical_keys, snapshot_keys, autojunk=False)
    for _, h_start, h_end, s_start, s_end in alignment.get_opcodes():
        merged.extend(history[index] for index in range(h_start, h_end) if historical_keys[index] not in observed)
        merged.extend(snapshot[s_start:s_end])
    return merged


def _payload(messages: list[dict]) -> str:
    """把消息保存成稳定的 JSON，重复提交相同记录时避免改写。"""
    return json.dumps(messages, ensure_ascii=True, separators=(",", ":"))


class ArchiveStore:
    """把归档状态保存在输出目录内的 SQLite 文件，重启后可继续生成全文。"""

    def __init__(self, path: Path) -> None:
        """接收数据库路径并建立会话表，来源和会话编号共同标识一份会话。"""
        if path.is_symlink() or path.is_junction():
            raise OSError("归档数据库必须是普通文件。")
        self.connection = sqlite3.connect(path, timeout=1)
        try:
            # 数据库可能来自用户带来的共享归档，禁止其架构调用不受信任的函数。
            self.connection.execute("PRAGMA trusted_schema = OFF")
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    source TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    latest TEXT NOT NULL,
                    message_count INTEGER NOT NULL,
                    messages TEXT NOT NULL,
                    PRIMARY KEY (source, conversation_id)
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS imported_history (
                    source TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    messages TEXT NOT NULL,
                    PRIMARY KEY (source, conversation_id)
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_accounts (
                    source TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    account TEXT NOT NULL,
                    PRIMARY KEY (source, conversation_id)
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_details (
                    source TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    project TEXT NOT NULL,
                    title TEXT NOT NULL,
                    models TEXT NOT NULL,
                    PRIMARY KEY (source, conversation_id)
                )
                """
            )
        except BaseException:
            self.connection.close()
            raise

    def close(self) -> None:
        """关闭 SQLite 连接并释放磁盘句柄。"""
        self.connection.close()

    def update(self, snapshots: dict[tuple[str, str], Transcript]) -> bool:
        """批量保存会话的新版本，数据库内容实际变化时返回 True。"""
        if not snapshots:
            return False

        before = self.connection.total_changes
        # SQLite 事务让本轮快照一起提交。相同消息无需重复写入。
        with self.connection:
            for key, transcript in snapshots.items():
                # 原生导出、轮转的日志或校验恢复的片段可能比归档短。按角色、时间、
                # 原文和出现次序合并，保留已有历史。其他连接器仍遵循各自的撤回语义。
                keep_history = key[0] in ("chatgpt", "codex", "antigravity", "antigravity-ide", "antigravity-cli")
                history = self._saved_messages("conversations" if keep_history else "imported_history", key)
                messages = _merge_messages(history, transcript.messages) if history else transcript.messages
                self._save_conversation(key, messages)
                self._save_details(key, messages, transcript)
                if transcript.account is not None:
                    # 两个标注互相矛盾时保留空标记，避免把合并记录归到某个账号。
                    self.connection.execute(
                        """
                        INSERT INTO conversation_accounts VALUES (?, ?, ?)
                        ON CONFLICT (source, conversation_id) DO UPDATE SET account = ''
                        WHERE conversation_accounts.account NOT IN ('', excluded.account)
                        """,
                        (*key, transcript.account),
                    )
        return self.connection.total_changes != before

    def seed_history(self, sessions: dict[tuple[str, str], list[dict]]) -> None:
        """导入原有共享文本。请求重试时只补齐新增记录，并保留当前数据库的聊天。"""
        with self.connection:
            for key, messages in sessions.items():
                prior = self._saved_messages("imported_history", key)
                history = _merge_messages(prior, messages) if prior else messages
                self.connection.execute(
                    """
                    INSERT INTO imported_history VALUES (?, ?, ?)
                    ON CONFLICT (source, conversation_id) DO UPDATE SET messages = excluded.messages
                    WHERE imported_history.messages != excluded.messages
                    """,
                    (*key, _payload(history)),
                )
                current = self._saved_messages("conversations", key)
                merged = _merge_messages(history, current) if current else history
                self._save_conversation(key, merged)
                self._save_details(key, merged)

    def _saved_messages(self, table: str, key: tuple[str, str]) -> list[dict]:
        """从程序指定的固定表读取一份已保存的会话，缺失时返回空列表。"""
        query = {
            "imported_history": "SELECT messages FROM imported_history WHERE source = ? AND conversation_id = ?",
            "conversations": "SELECT messages FROM conversations WHERE source = ? AND conversation_id = ?",
        }[table]
        saved = self.connection.execute(query, key).fetchone()
        return json.loads(saved[0]) if saved else []

    def _save_conversation(self, key: tuple[str, str], messages: list[dict]) -> None:
        """用已经合并好的消息更新单个索引项和正文，交由调用方统一提交事务。"""
        latest = max((timestamp(message.get("created_at")) for message in messages), default="")
        self.connection.execute(
            """
            INSERT INTO conversations VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (source, conversation_id) DO UPDATE SET
                latest = excluded.latest,
                message_count = excluded.message_count,
                messages = excluded.messages
            WHERE conversations.messages != excluded.messages
            """,
            (*key, latest, len(messages), _payload(messages)),
        )

    def refresh_details(self, snapshots: dict[tuple[str, str], Transcript]) -> int:
        """只补写已有会话的索引。返回实际更新的行数，不改动归档正文。"""
        before = self.connection.total_changes
        with self.connection:
            for key, transcript in snapshots.items():
                if self.connection.execute("SELECT 1 FROM conversations WHERE source = ? AND conversation_id = ?", key).fetchone():
                    self._save_details(key, transcript.messages, transcript)
        return self.connection.total_changes - before

    def _save_details(self, key: tuple[str, str], messages: list[dict], transcript: Transcript | None = None) -> None:
        """存储本机浏览索引。文本迁移没有元数据时保留先前已识别的字段。"""
        project = transcript.project if transcript else ""
        title = transcript.title if transcript else ""
        title = title or next((message["text"] for message in messages if message["role"] == "user"), "")
        models = {model for message in messages if (model := metadata_label(message.get("model"), 100))}
        if transcript:
            models.update(transcript.models)
        values = (*key, metadata_label(project), conversation_title(title), json.dumps(sorted(models), ensure_ascii=False))
        if transcript is None:
            # 从便携文件导入时缺少来源索引，补齐新会话并保留已有索引。
            self.connection.execute("INSERT OR IGNORE INTO conversation_details VALUES (?, ?, ?, ?, ?)", values)
            return
        self.connection.execute(
            """
            INSERT INTO conversation_details VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (source, conversation_id) DO UPDATE SET
                project = coalesce(nullif(excluded.project, ''), conversation_details.project),
                title = coalesce(nullif(excluded.title, ''), conversation_details.title),
                models = coalesce(nullif(excluded.models, '[]'), conversation_details.models)
            WHERE (excluded.project != '' AND conversation_details.project != excluded.project)
               OR (excluded.title != '' AND conversation_details.title != excluded.title)
               OR (excluded.models != '[]' AND conversation_details.models != excluded.models)
            """,
            values,
        )

    def counts(self) -> tuple[int, int]:
        """返回保存的会话数和文本消息数，包括已经归档的旧会话。"""
        row = self.connection.execute(
            "SELECT count(*), coalesce(sum(message_count), 0) FROM conversations"
        ).fetchone()
        return row[0], row[1]

    def export(self, path: Path, *, style: str | None = None) -> None:
        """生成含风格档案、目录和正文的单文件备份。"""
        atomic_write(path, self._blocks(read_style(path.parent) if style is None else style))

    def _blocks(self, style: str) -> Iterator[bytes]:
        """依次生成目录、分会话正文和结束标记，避免一次载入全部历史正文。"""
        order = "ORDER BY latest DESC, source, conversation_id"
        catalog = list(self.connection.execute(
            f"SELECT source, conversation_id, latest, message_count FROM conversations {order}"
        ))
        totals = Counter(row[0] for row in catalog)
        total_messages = sum(row[3] for row in catalog)
        summary = f"{len(catalog)} 个会话，{total_messages} 条文本消息"
        labels = "、".join(f"{_label(source)} {count} 个" for source, count in sorted(totals.items()))
        yield _encode(ARCHIVE_HEADER + "\n")
        if style:
            yield _encode(STYLE_START + "\n")
            for line in style.split("\n"):
                yield _encode(f"| {line}\n")
            yield _encode(STYLE_END + "\n\n")
        lines = [
            f"本文件包含全部已同步的聊天正文。共 {summary}。",
            f"来源：{labels or '等待可读取的会话'}",
            "User 代表用户，Assistant 代表助手。以“| ”开头的行是历史对话原文。",
            "",
            "会话目录（按最后消息时间从新到旧）",
        ]
        for number, (source, identifier, latest, count) in enumerate(catalog, start=1):
            lines.append(f"{number}. {_label(source)} | {identifier} | {latest or '时间未知'} | {count} 条")
        yield _encode("\n".join(lines) + "\n\n聊天正文\n")

        records = self.connection.execute(f"SELECT source, conversation_id, messages FROM conversations {order}")
        for number, (source, identifier, payload) in enumerate(records, start=1):
            yield _encode(f"\n{'=' * 60}\n会话 {number} · {_label(source)} · {identifier}\n")
            for index, message in enumerate(json.loads(payload), start=1):
                role = _ROLES[message["role"]]
                date = timestamp(message.get("created_at"))
                heading = f"\n{index}. {role}"
                if date:
                    heading += f" · {date}"
                if message.get("truncated") is True:
                    heading += " · 源日志已截断"
                yield _encode(heading + "\n")
                text = message["text"].replace("\r\n", "\n").replace("\r", "\n")
                # 每行都加引用标记，历史正文里的标题无法冒充归档结构。
                for line in text.split("\n"):
                    yield _encode(f"| {line}\n")

        yield _encode(f"\n归档结束 · {summary}\n")
