"""manual_import.py 在不启动后台的情况下预览并单向合并 ChatGPT 或本机对话。"""

from contextlib import closing  # 标准库 contextlib 模块，确保在释放写锁前关闭 SQLite。
from dataclasses import dataclass  # 标准库 dataclasses 模块，封装待确认的导入批次。
from datetime import UTC, datetime  # 标准库 datetime 模块，记录本次更新的 UTC 时间。
import hashlib  # 标准库 hashlib 模块，按摘要复用同一份便携归档备份。
import json  # 标准库 json 模块，序列化本机状态报告。
from pathlib import Path  # 标准库 pathlib 模块，限定输入与输出的位置。

from . import app  # 项目 app 模块，复用同步扫描、目录检查和独占锁。
from .archive_setup import legacy_writer_guard, prepare_confirmed  # 项目 archive_setup 模块，保护旧版共享目录。
from .chatgpt_export import read_export  # 项目 chatgpt_export 模块，只读原生分片。
from .source_inventory import pending_counts  # 项目 source_inventory 模块，保留本轮未扫描来源的待处理提示。
from .source import Transcript  # 项目 source 模块，统一各入口的消息结构。
from .storage import ArchiveStore, atomic_write  # 项目 storage 模块，提交数据库并原子发布便携文本。
from .style_profile import read_style  # 项目 style_profile 模块，保留已有风格档案。


@dataclass(frozen=True)
class ImportBatch:
    """保存预览时已读取的内容。确认时直接合并这份快照，避免选定文件随后被替换。"""

    records: dict[tuple[str, str], Transcript]
    pending: dict[str, int]

    def summary(self) -> str:
        """返回会话和消息的预览总数，避免把原文送入确认对话框。"""
        count = sum(len(chat.messages) for chat in self.records.values())
        warning = f"另有 {sum(self.pending.values())} 个来源文件或会话待核对。" if any(self.pending.values()) else ""
        return f"读取到 {len(self.records)} 个会话、{count} 条文字消息。{warning}"


def preview(output: Path, export: Path | None = None) -> ImportBatch:
    """导出目录由系统选择器指定。未提供时明确限制为 Codex 和 Antigravity 的本地日志。"""
    if export is not None:
        app.validate_destination(output, {"chatgpt": export})
        chats = read_export(export)
        batch = ImportBatch({("chatgpt", key): chat for key, chat in chats.items()}, {})
    else:
        roots = {k: v for k, v in app.default_sources().items() if k == "codex" or k.startswith("antigravity")}
        app.validate_destination(output, roots)
        records, pending = app._gather(app._make_readers(roots), None)
        batch = ImportBatch(records, pending)
    if not batch.records:
        raise ValueError("没有可导入的文字会话，请核对来源目录和日志格式。")
    return batch


def _backup_text(archive: Path, state: Path) -> None:
    """按内容摘要备份确认前的便携文件。逐块读取，避免大型归档常驻内存。"""
    if not archive.exists():
        return
    backups = state / "import-backups"
    app._ordinary_directory(backups)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        backup = backups / f"AI-ALL.{digest}.txt"
        if backup.is_symlink() or backup.is_junction():
            raise OSError("导入备份必须为普通文件。")
        if backup.exists():
            with backup.open("rb") as saved:
                if hashlib.file_digest(saved, "sha256").hexdigest() != digest:
                    raise OSError("旧备份校验失败，已取消导入。")
            return
        stream.seek(0)
        atomic_write(backup, iter(lambda: stream.read(1024 * 1024), b""))


def merge_once(output: Path, batch: ImportBatch) -> tuple[int, int]:
    """仅合并用户已确认的快照，返回净增会话数和消息数。禁止与后台进程同时写入。"""
    app.validate_destination(output)
    prepare_confirmed(output)
    with legacy_writer_guard(output):
        archive, state = app._prepare(output)
        with app._directory_lock(state / "sync.lock"), closing(ArchiveStore(state / "archive.sqlite3")) as store:
            style = read_style(output)
            _backup_text(archive, state)
            before = store.counts()
            store.update(batch.records)
            store.export(archive, style=style)
            conversations, messages = store.counts()
            # 单次操作不参与后台监听。记录实际结果，避免显示上一次运行的旧状态。
            pending = dict(pending_counts(output))
            pending.update(batch.pending)
            report = {
                "conversation_count": conversations, "message_count": messages,
                "pending_by_source": pending, "watching": False, "observed_sources": [],
                "export_error": None, "style_error": None, "updated_at_utc": datetime.now(UTC).isoformat(),
            }
            atomic_write(state / app.STATUS_NAME, ((json.dumps(report, indent=2) + "\n").encode("utf-8"),))
            return conversations - before[0], messages - before[1]
