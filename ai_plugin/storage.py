"""在本机保存会话快照，并把多个来源写入一份独立的 UTF-8 文本。"""

from collections import Counter  # 标准库计数器，统计每个来源的归档会话数。
from collections.abc import Iterable, Iterator  # 标准库迭代接口，用于流式写入。
from datetime import UTC, datetime  # 标准库时间类型，统一时间格式以便排序。
import json  # 标准库 JSON 模块，序列化一份会话的文本消息。
import os  # 标准库系统模块，把完整临时文件刷新到磁盘。
from pathlib import Path  # 标准库路径类型，定位归档目标和临时文件。
import sqlite3  # 标准库数据库模块，在本机按会话保存快照。
from tempfile import NamedTemporaryFile  # 标准库临时文件工厂，生成独立的临时路径。

from .source import Transcript  # 项目会话数据类型，各读取器返回同一种结构。


ARCHIVE_NAME = "AI-ALL.txt"
ARCHIVE_HEADER = "AI-Plugin · AI 聊天合并归档（UTF-8）"
SOURCE_LABELS = {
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


class ArchiveStore:
    """把归档状态保存在输出目录内的 SQLite 文件，重启后可继续生成全文。"""

    def __init__(self, path: Path) -> None:
        """接收数据库路径并建立会话表，来源和会话编号共同标识一份会话。"""
        if path.is_symlink() or path.is_junction():
            raise OSError("归档数据库必须是普通文件。")
        self.connection = sqlite3.connect(path, timeout=1)
        try:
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

        rows = []
        for (source, identifier), transcript in snapshots.items():
            latest = max((timestamp(message.get("created_at")) for message in transcript.messages), default="")
            payload = json.dumps(transcript.messages, ensure_ascii=True, separators=(",", ":"))
            rows.append((source, identifier, latest, len(transcript.messages), payload))

        before = self.connection.total_changes
        # SQLite 事务让本轮快照一起提交。相同消息无需重复写入。
        with self.connection:
            self.connection.executemany(
                """
                INSERT INTO conversations VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (source, conversation_id) DO UPDATE SET
                    latest = excluded.latest,
                    message_count = excluded.message_count,
                    messages = excluded.messages
                WHERE conversations.messages != excluded.messages
                """,
                rows,
            )
        return self.connection.total_changes != before

    def counts(self) -> tuple[int, int]:
        """返回保存的会话数和文本消息数，包括已经归档的旧会话。"""
        row = self.connection.execute(
            "SELECT count(*), coalesce(sum(message_count), 0) FROM conversations"
        ).fetchone()
        return row[0], row[1]

    def export(self, path: Path) -> None:
        """用当前数据库生成含目录和完整正文的单文件归档。"""
        atomic_write(path, self._blocks())

    def _blocks(self) -> Iterator[bytes]:
        """依次生成目录、分会话正文和结束标记，避免一次载入全部历史正文。"""
        order = "ORDER BY latest DESC, source, conversation_id"
        catalog = list(self.connection.execute(
            f"SELECT source, conversation_id, latest, message_count FROM conversations {order}"
        ))
        totals = Counter(row[0] for row in catalog)
        total_messages = sum(row[3] for row in catalog)
        summary = f"{len(catalog)} 个会话，{total_messages} 条文本消息"
        labels = "、".join(f"{_label(source)} {count} 个" for source, count in sorted(totals.items()))
        lines = [
            ARCHIVE_HEADER,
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
