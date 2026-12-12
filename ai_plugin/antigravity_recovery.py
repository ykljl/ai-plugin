"""antigravity_recovery.py 在两份日志均损坏时，逐条核验完整日志中仍可读的可见消息。"""

from contextlib import closing  # 标准库 contextlib 模块，保证只读连接退出时立即关闭。
import json  # 标准库 json 模块，单独解析每一条已换行的记录。
import os  # 标准库 os 模块，核对打开的文件是否仍为预期版本。
from pathlib import Path  # 标准库 pathlib 模块，定位所选来源的日志和同编号数据库。
import sqlite3  # 标准库 SQLite 模块，使用只读事务确认步骤类型和正文是否匹配。
import stat  # 标准库 stat 模块，排除设备、目录和其他特殊文件。

from .source import (  # 项目 source 模块，复用正常解析时的角色、请求正文和文件安全检查。
    Transcript, _CHAT_ROLES, _FULL_NAME, _REGULAR_NAME, _fingerprint, _is_real_directory,
    _is_reparse_point, _message_time, _user_request_text, metadata_label,
)


# 使用独立的来源文件标记，方便在核验和测试时识别部分恢复的快照。
VERIFIED_PARTIAL_SOURCE = _FULL_NAME + "#verified-partial"
_STEP_TYPES = {"user": 14, "assistant": 15}


def _file_version(path: Path, *, optional: bool = False) -> tuple | None:
    """取得普通文件的版本指纹。SQLite 辅助文件可以不存在，但不能指向其他位置。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise
    if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
        raise OSError("恢复所需的文件必须是普通文件。")
    return _fingerprint(info)


def _signature(root: Path, database: Path, log_dir: Path, damaged: dict[Path, tuple]) -> tuple:
    """检查两份日志及数据库版本。WAL 中可能先于主库出现新步骤，必须将其计入缓存键。"""
    parents = (root, database.parent, root / "brain", log_dir.parent.parent, log_dir.parent, log_dir)
    if not all(_is_real_directory(folder) for folder in parents):
        raise OSError("日志或会话数据库目录已发生变化。")
    logs = (log_dir / _FULL_NAME, log_dir / _REGULAR_NAME)
    versions = tuple(_file_version(path) for path in logs)
    if versions != tuple(damaged.get(path) for path in logs):
        raise OSError("日志正在更改。")
    # 共享内存会因 SQLite 的读锁而变化，只验证它是普通文件，不把锁状态作为内容变更。
    _file_version(database.with_suffix(".db-shm"), optional=True)
    journal = _file_version(database.with_suffix(".db-journal"), optional=True)
    if journal is not None and journal[-1]:
        raise OSError("数据库仍有回滚日志，等待下一次读取。")
    return versions, _file_version(database), _file_version(database.with_suffix(".db-wal"), optional=True)


def _verified_message(db: sqlite3.Connection, row: object) -> dict | None:
    """严格核对可见角色、步骤编号和完整 UTF-8 字节。数据库仅作判断，绝不提取其正文。"""
    if not isinstance(row, dict):
        return None
    step = row.get("step_index")
    kind = row.get("type")
    role = _CHAT_ROLES.get(kind) if isinstance(kind, str) else None
    text = row.get("content")
    if type(step) is not int or not 0 <= step < 2**63 or not role or not isinstance(text, str):
        return None
    truncated = row.get("truncated_fields")
    if isinstance(truncated, list) and "content" in truncated:
        return None
    if role == "user":
        text = _user_request_text(text)
    if not text.strip():
        return None

    # 两个 instr 参数都是 BLOB，SQLite 按字节搜索。只取布尔值，并拒绝同一编号存在多行的异常库。
    result = db.execute("""
        SELECT typeof(idx) = 'integer' AND typeof(step_type) = 'integer' AND step_type = ?
           AND typeof(step_payload) = 'blob' AND instr(step_payload, ?) > 0
        FROM steps WHERE idx = ? LIMIT 2
    """, (_STEP_TYPES[role], text.encode("utf-8"), step)).fetchall()
    if result != [(1,)]:
        return None
    created = row.get("created_at")
    if not isinstance(created, str) or _message_time(created) is None:
        created = None
    message = {"role": role, "text": text, "created_at": created, "step_index": step}
    if role == "assistant" and (model := metadata_label(row.get("model"), 100)):
        message["model"] = model
    return message


def _read_verified(database: Path, full: Path, version: tuple) -> Transcript | None:
    """仅使用完整日志中的独立合法行。相同步骤只接受内容和元数据均一致的唯一消息。"""
    messages: dict[int, dict | None] = {}
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        if db.execute("SELECT type FROM pragma_table_list WHERE schema='main' AND name='steps'").fetchone() != ("table",):
            return None
        with full.open("rb") as handle:
            if _fingerprint(os.fstat(handle.fileno())) != version:
                raise OSError("日志已替换。")
            for number, line in enumerate(handle):
                if not line.endswith(b"\n"):
                    # 不能把写入中的尾行当作已结束的消息。
                    continue
                try:
                    row = json.loads(line.decode("utf-8-sig" if number == 0 else "utf-8"))
                    message = _verified_message(db, row)
                except (ValueError, RecursionError):
                    continue
                if message is None:
                    continue
                index = message["step_index"]
                if index in messages and messages[index] != message:
                    messages[index] = None  # 冲突永久撤销该步，后续重复行也不能恢复它。
                else:
                    messages[index] = message
            if _fingerprint(os.fstat(handle.fileno())) != version:
                raise OSError("日志读取期间发生变化。")
    ordered = [message for _, message in sorted(messages.items()) if message is not None]
    return Transcript(ordered, VERIFIED_PARTIAL_SOURCE) if ordered else None


class PartialRecovery:
    """按会话缓存核验结果，文件没有变化时不再扫描损坏日志或查询步骤库。"""

    def __init__(self) -> None:
        """每个实例只服务于当前读取器下的一个会话。"""
        self._signature: tuple | None = None
        self._transcript: Transcript | None = None

    def read(self, root: Path, identifier: str, log_dir: Path, damaged: dict[Path, tuple]) -> Transcript | None:
        """仅在两个坏行指纹及 SQLite 内容版本均稳定时返回核验结果，否则由下一轮重试。"""
        database = root / "conversations" / (identifier + ".db")
        full = log_dir / _FULL_NAME
        try:
            before = _signature(root, database, log_dir, damaged)
            if before == self._signature:
                return self._transcript
            transcript = _read_verified(database, full, damaged[full])
            if before != _signature(root, database, log_dir, damaged):
                return None
        except (OSError, sqlite3.Error):
            return None
        self._signature = before
        self._transcript = transcript
        return transcript
