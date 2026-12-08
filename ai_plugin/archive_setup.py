"""检测共享目录，只有确认后才备份并纳入以前的聊天记录。"""

from collections import defaultdict  # 标准库字典工具，把旧版逐条消息归到原会话。
from contextlib import closing, contextmanager  # 标准库上下文工具，负责关闭数据库和锁文件。
from dataclasses import dataclass  # 标准库数据类，向设置窗口返回识别结果和记录数量。
import hashlib  # 标准库哈希模块，为原始文本备份生成稳定的文件名。
import msvcrt  # Windows 标准库，对新旧同步进程共享的锁文件加字节锁。
import os  # 标准库系统模块，读取 Windows 文件属性。
from pathlib import Path  # 标准库路径类型，固定所有归档和备份位置。
import re  # 标准库正则模块，识别公开的文本归档格式。
import sqlite3  # 标准库数据库模块，以只读方式检查现有会话库。
import stat  # 标准库文件类型模块，拒绝读取链接或 Windows 重解析点。

from .legacy_memory import parse_legacy, read_archive_bytes  # 项目旧版归档验证和原文读取。
from .storage import ARCHIVE_HEADER, ARCHIVE_NAME, SOURCE_LABELS, ArchiveStore, atomic_write, timestamp  # 项目统一归档格式和保存工具。


_STATE_NAME = ".ai-plugin"
_DATABASE_NAME = "archive.sqlite3"
_LEGACY_HEADER = "AI 聊天合并归档（UTF-8）"
_BODY_START = "\n\n聊天正文\n"
_FOOTER = re.compile(r"\n归档结束 · ([0-9]{1,7}) 个会话，([0-9]{1,7}) 条文本消息\n\Z")
_SECTION = re.compile(r"\n={60}\n会话 ([0-9]{1,7}) · ([^\n]+) · ([A-Za-z0-9][A-Za-z0-9_.-]{0,127})\n")
_MESSAGE = re.compile(r"([0-9]{1,7})\. (User|Assistant)(?: · ([0-9T:Z.+-]+))?( · 源日志已截断)?")
_EXTERNAL_SOURCE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_SOURCE_IDS = {label: source for source, label in SOURCE_LABELS.items()}
_ROLES = {"User": "user", "Assistant": "assistant"}

type _Sessions = dict[tuple[str, str], list[dict]]


@dataclass(frozen=True)
class FolderInspection:
    """共享目录的归档类型，以及可识别的会话数和文本消息数。"""

    kind: str
    conversations: int = 0
    messages: int = 0


class LegacySyncActiveError(OSError):
    """旧版同步进程仍持有共享目录的写入锁。"""


def _ordinary(path: Path, *, directory: bool = False) -> bool:
    """检查普通文件或目录，路径缺失时返回 False，链接或类型不符时拒绝。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    matches = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if reparse or not matches:
        raise OSError("归档目录或内部文件不是普通路径。")
    return True


def _database_check(path: Path) -> tuple[int, int] | None:
    """验证现有 AI-Plugin 会话表，读取数量时不建库也不建立 WAL 辅助文件。"""
    if not _ordinary(path):
        return None
    with path.open("rb") as handle:
        # 当前归档库用普通回滚日志。拒绝其他数据库模式，避免预览时创建 WAL 文件。
        header = handle.read(20)
    if not header.startswith(b"SQLite format 3\x00") or header[18:20] != b"\x01\x01":
        raise ValueError("无法识别归档数据库。")
    uri = path.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        table = db.execute("SELECT type FROM sqlite_master WHERE name = 'conversations'").fetchone()
        columns = {row[1] for row in db.execute("PRAGMA table_info(conversations)")}
        if table != ("table",) or not {"source", "conversation_id", "latest", "message_count", "messages"} <= columns:
            raise ValueError("目录下的数据库没有可识别的会话表。")
        count, messages = db.execute("SELECT count(*), coalesce(sum(message_count), 0) FROM conversations").fetchone()
        if type(messages) is not int or messages < 0:
            raise ValueError("归档消息计数不正确。")
        return count, messages


def _header_and_end(path: Path) -> tuple[str, str]:
    """小范围读取归档头尾，快速检查大型现有归档是否完整结束。"""
    with path.open("rb") as handle:
        head = handle.readline(256).decode("utf-8").rstrip("\r\n")
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - 256))
        # 尾部读取可能从某个中文字符中间开始，完整的结束行仍然保持 UTF-8。
        end = handle.read(256).decode("utf-8", errors="replace").replace("\r\n", "\n")
    return head, end


def _parse_current_messages(body: str) -> list[dict]:
    """验证新版导出正文，只把带有引用标记的行当作历史消息。"""
    messages = []
    pending = None
    quoted: list[str] = []

    def finish() -> None:
        """把已经读取的多行引用拼回一条聊天消息。"""
        if pending is not None:
            if not quoted:
                raise ValueError("归档缺少聊天正文。")
            pending["text"] = "\n".join(quoted)
            messages.append(pending)

    for line in body.split("\n"):
        match = _MESSAGE.fullmatch(line)
        if match:
            finish()
            index, speaker, date, truncated = match.groups()
            if int(index) != len(messages) + 1:
                raise ValueError("归档消息顺序不完整。")
            pending = {"role": _ROLES[speaker], "created_at": timestamp(date), "step_index": None}
            if truncated:
                pending["truncated"] = True
            quoted = []
        elif line.startswith("| ") and pending is not None:
            quoted.append(line[2:])
        elif line:
            raise ValueError("无法识别归档中的正文格式。")

    finish()
    return messages


def _parse_current(data: bytes) -> _Sessions:
    """把只有 AI-ALL.txt 而没有数据库的新版归档还原为可导入会话。"""
    text = data.decode("utf-8").replace("\r\n", "\n")
    footer = _FOOTER.search(text)
    if footer is None or not text.startswith(ARCHIVE_HEADER + "\n"):
        raise ValueError("缺少新版归档的结束标记。")
    prefix, marker, body = text[:footer.start()].partition(_BODY_START)
    if not marker or "\n会话目录" not in prefix:
        raise ValueError("新版归档缺少会话目录或正文。")
    sections = _SECTION.split(body)
    count, messages = map(int, footer.groups())
    if sections[0].strip() or len(sections) != count * 4 + 1:
        raise ValueError("归档会话分段不完整。")

    sessions = {}
    for index in range(count):
        header, label, identifier, content = sections[index * 4 + 1:index * 4 + 5]
        source = _SOURCE_IDS.get(label)
        if source is None and _EXTERNAL_SOURCE.fullmatch(label):
            source = "inbox:" + label
        if int(header) != index + 1 or source is None or (source, identifier) in sessions:
            raise ValueError("归档会话的编号或来源不正确。")
        sessions[source, identifier] = _parse_current_messages(content)
    if sum(map(len, sessions.values())) != messages:
        raise ValueError("归档消息数量不完整。")
    return sessions


def _parse_text(data: bytes, head: str) -> _Sessions:
    """按标题区分新版和早期文本格式，并恢复共享记录的统一结构。"""
    if head == ARCHIVE_HEADER:
        return _parse_current(data)
    if head != _LEGACY_HEADER:
        raise ValueError("文件没有可识别的 AI-Plugin 标题。")
    messages = defaultdict(list)
    for source, identifier, role, date, text in parse_legacy(data):
        messages[source, identifier].append({"role": role, "text": text, "created_at": date, "step_index": None})
    return dict(messages)


def read_exported_messages(output: Path) -> list[tuple[str, str, str, str, str]]:
    """从经过校验的共享文本还原消息，兼容旧同步器与新版单文件副本。"""
    if not _ordinary(output, directory=True):
        raise FileNotFoundError
    data = read_archive_bytes(output)
    header = data.split(b"\n", 1)[0].decode("utf-8").rstrip("\r")
    sessions = _parse_text(data, header)
    return [
        (source, identifier, message["role"], message["created_at"], message["text"])
        for (source, identifier), messages in sessions.items()
        for message in messages
    ]


def _inspect(output: Path) -> tuple[FolderInspection, bytes, _Sessions]:
    """探测归档格式，并为需要导入的目录保留已经验证过的原始字节。"""
    _ordinary(output, directory=True)
    state = output / _STATE_NAME
    _ordinary(state, directory=True)
    database = _database_check(state / _DATABASE_NAME)
    archive = output / ARCHIVE_NAME
    if not _ordinary(archive):
        if database is None:
            return FolderInspection("empty"), b"", {}
        return FolderInspection("current", *database), b"", {}
    head, end = _header_and_end(archive)
    if head == ARCHIVE_HEADER and database is not None:
        if _FOOTER.search(end) is None:
            raise ValueError("现有文本归档不完整。")
        return FolderInspection("current", *database), b"", {}
    data = read_archive_bytes(output)
    sessions = _parse_text(data, head)
    inspection = FolderInspection("legacy", len(sessions), sum(map(len, sessions.values())))
    return inspection, data, sessions


def inspect_folder(output: Path) -> FolderInspection:
    """查看用户选择的目录及既有记录数。预览时不创建文件、不读取原应用聊天。"""
    try:
        inspection, _, _ = _inspect(output)
    except (OSError, ValueError, sqlite3.Error):
        return FolderInspection("unrecognized")
    return inspection


@contextmanager
def _byte_lock(path: Path, error_type: type[OSError], message: str, *, create: bool = True):
    """和已有同步程序在同一文件的同一字节上加锁，句柄关闭时由 Windows 释放。"""
    if not _ordinary(path) and not create:
        yield
        return
    with path.open("a+b" if create else "r+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise error_type(message) from error
        yield


@contextmanager
def legacy_writer_guard(output: Path, *, create: bool = False):
    """沿用早期同步器的写锁，防止新旧程序同时写入同一份共享归档。"""
    with _byte_lock(
        output / ".sync.lock", LegacySyncActiveError, "旧版同步仍在写入这里。", create=create
    ):
        yield


def prepare_confirmed(output: Path) -> FolderInspection:
    """用户确认后，把可识别的原有文本备份并合入新数据库，再原子更新共享文件。"""
    inspection = inspect_folder(output)
    if inspection.kind == "unrecognized":
        raise FileExistsError("无法安全识别现有归档，请保留原文件并另选目录。")
    if inspection.kind != "legacy":
        return inspection

    with legacy_writer_guard(output, create=True):
        state = output / _STATE_NAME
        _ordinary(state, directory=True)
        state.mkdir(exist_ok=True)
        with _byte_lock(state / "sync.lock", OSError, "已有 AI-Plugin 同步进程在使用此目录。"):
            # 等待两个写锁以后再读一次，防止预览与实际导入的文件版本不同。
            inspection, data, sessions = _inspect(output)
            if inspection.kind != "legacy":
                return inspection
            backups = state / "import-backups"
            _ordinary(backups, directory=True)
            backups.mkdir(exist_ok=True)
            # 用内容哈希命名，同一份导入重试时复用备份，后续版本保留各自的原文。
            backup = backups / f"AI-ALL.{hashlib.sha256(data).hexdigest()}.txt"
            if _ordinary(backup):
                if read_exact_backup(backup, len(data)) != data:
                    raise OSError("已有备份与本次要导入的归档不一致。")
            else:
                atomic_write(backup, (data,))

            database = state / _DATABASE_NAME
            with closing(ArchiveStore(database)) as store:
                store.seed_history(sessions)
                store.export(output / ARCHIVE_NAME)
                return FolderInspection("current", *store.counts())


def read_exact_backup(path: Path, size: int) -> bytes:
    """仅读取比较所需的字节，防止错误的同名备份触发无界读取。"""
    with path.open("rb") as handle:
        return handle.read(size + 1)
