"""连接多个本地聊天来源，按固定间隔更新所选目录内的一份文本。"""

from collections.abc import Callable  # 标准库可调用类型，用于桌面端请求后台停止。
from contextlib import ExitStack, closing, contextmanager  # 标准库上下文工具，按顺序释放数据库和两代兼容锁。
from dataclasses import replace  # 标准库 dataclasses 模块，保留聊天正文，仅补充元数据。
from datetime import UTC, datetime  # 标准库时间类型，用于同步状态的更新时间。
import errno  # 标准库错误编号，用于区分 Windows 共享锁被占用和其他读取错误。
import json  # 标准库 JSON 模块，保存可供桌面界面读取的同步状态。
import msvcrt  # Windows 标准库，用文件锁避免同一目录有两个写入进程。
import os  # 标准库系统模块，读取 Codex 和 Claude Code 的可选目录配置。
from pathlib import Path  # 标准库路径类型，用于定位和验证源目录与归档目录。
import sqlite3  # 标准库数据库模块，识别可以稍后重试的数据库错误。
import sys  # 标准库运行时模块，向命令行报告启动错误。
import time  # 标准库时间模块，控制连续检查间隔。

from .archive_setup import legacy_writer_guard  # 项目兼容锁，阻止旧同步器与新版同时写同一份归档。
from .chatgpt_export import ChatGPTReader  # 项目 chatgpt_export 模块，仅读取用户明确指定的导出目录。
from .codex_index import codex_index  # 项目 Codex 原始标题和项目索引。
from .codex_source import CodexReader  # 项目连接器，读取 Codex 的普通和压缩会话。
from .extra_sources import ClaudeReader, GeminiReader  # 项目连接器，读取两种命令行 AI 的日志。
from .inbox import InboxReader  # 项目连接器，接收其他软件写入的本地 JSON 快照。
from .source import SourceReader, Transcript  # 项目连接器和公共会话数据类型。
from .storage import ARCHIVE_HEADER, ARCHIVE_NAME, ArchiveStore, atomic_write  # 项目单文件存储模块。
from .style_profile import read_embedded_style, read_style  # 项目风格读取模块，监测编辑并保留最近可用的档案。


STATE_NAME = ".ai-plugin"
STATUS_NAME = "status.json"
INTERVAL_SECONDS = 1.0


def default_sources() -> dict[str, Path]:
    """按当前 Windows 账户定位内置来源，可由软件自己的环境变量改变位置。"""
    profile = Path.home()
    gemini_root = profile / ".gemini"
    return {
        "codex": Path(os.environ.get("CODEX_HOME") or profile / ".codex"),
        "antigravity": gemini_root / "antigravity",
        "antigravity-ide": gemini_root / "antigravity-ide",
        "antigravity-cli": gemini_root / "antigravity-cli",
        "claude-code": Path(os.environ.get("CLAUDE_CONFIG_DIR") or profile / ".claude"),
        "gemini-cli": gemini_root,
    }


def _ordinary_directory(path: Path) -> None:
    """创建或检查普通目录，避免把受管理的数据写入链接指向的位置。"""
    if path.is_symlink() or path.is_junction():
        raise OSError("状态或接入目录必须是普通文件夹。")
    path.mkdir(parents=True, exist_ok=True)


@contextmanager
def _directory_lock(path: Path):
    """在同步运行期间独占目录锁，同一路径的第二个写入进程会立即退出。"""
    if path.is_symlink() or path.is_junction():
        raise OSError("同步锁必须是普通文件。")
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise OSError("所选目录已有一个 MemoryHub 同步进程。") from error
        # 关闭文件句柄时由 Windows 释放锁，退出进程后也能重新启动。
        yield


def archive_sync_running(output: Path) -> bool:
    """探测已有归档写入锁，支持桌面后台与命令行 watch 两种入口。"""
    state = output / STATE_NAME
    path = state / "sync.lock"
    if state.is_symlink() or state.is_junction() or path.is_symlink() or path.is_junction():
        return False
    try:
        with path.open("r+b") as handle:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EDEADLK):
                    return True
                raise
    except (FileNotFoundError, PermissionError):
        return False
    return False


def validate_destination(output: Path, roots: dict[str, Path] | None = None) -> None:
    """只验证归档与原始日志目录彼此独立，选择文件夹时可以先执行。"""
    destination = output.resolve()
    locations = default_sources() if roots is None else roots
    for name, original in locations.items():
        source = original.resolve()
        # Gemini 的根目录也包含 Antigravity，统一拒绝源与目标互相嵌套。
        if destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError(f"归档目录必须与 {name} 的原始数据目录分开。")


def _prepare(output: Path) -> tuple[Path, Path]:
    """为已验证的目录准备输出和状态路径，保护同名的其他文件。"""
    output.mkdir(parents=True, exist_ok=True)
    archive = output / ARCHIVE_NAME
    state = output / STATE_NAME
    if archive.is_symlink() or archive.is_junction():
        raise OSError("不允许覆盖链接形式的 AI-ALL.txt。")
    if archive.exists():
        if not (state / "archive.sqlite3").is_file():
            raise FileExistsError("该目录已有 AI-ALL.txt。请选择另一个归档目录。")
        with archive.open(encoding="utf-8") as current:
            if current.readline().rstrip("\r\n") != ARCHIVE_HEADER:
                raise FileExistsError("该目录已有另一份 AI-ALL.txt。请选择另一个目录。")

    _ordinary_directory(state)
    _ordinary_directory(state / "inbox")
    return archive, state


def _gather(readers: dict, inbox: InboxReader | None) -> tuple[dict[tuple[str, str], Transcript], dict[str, int]]:
    """扫描已启用的输入，将每份会话放在对应来源名下，返回本轮待处理数量。"""
    pending: dict[str, int] = {}
    snapshots: dict[tuple[str, str], Transcript] = {}
    for name, reader in readers.items():
        try:
            result = reader.scan()
        except (OSError, ValueError, RecursionError):
            pending[name] = 1
            continue
        # Antigravity 另外报告存在数据库但缺少可用日志的会话。
        if isinstance(reader, SourceReader):
            records, missing, incomplete = result
            pending[name] = len(set(missing) | set(incomplete))
        else:
            records, incomplete = result
            pending[name] = len(incomplete)
        if name == "codex":
            index, _ = codex_index(reader.root)
            for identifier, transcript in records.items():
                title, project = index.get(identifier, ("", ""))
                # 保留原日志已有的标题。SQLite 暂无该字段时，避免空字符串覆盖可读名称。
                if title or project:
                    transcript = replace(transcript, title=title or transcript.title, project=project or transcript.project)
                snapshots[name, identifier] = transcript
        else:
            snapshots.update({(name, identifier): transcript for identifier, transcript in records.items()})

    # 手动单次更新只合并预览中明确列出的来源，不顺带读取其他接入目录。
    if inbox is None:
        return snapshots, pending
    try:
        received, incomplete = inbox.scan()
        pending["inbox"] = len(incomplete)
        for (name, identifier), transcript in received.items():
            # 给扩展来源单独命名空间，防止它覆盖同编号的内置来源。
            snapshots[f"inbox:{name}", identifier] = transcript
    except (OSError, ValueError, RecursionError):
        pending["inbox"] = 1
    return snapshots, pending


def refresh_archive_index(output: Path, sources: dict[str, Path] | None = None) -> int:
    """扫描本机来源并为现有归档补充项目和模型。只写索引表，已有聊天全文不变。"""
    output = output.resolve(strict=True)
    roots = default_sources() if sources is None else sources
    validate_destination(output, roots)
    state = output / STATE_NAME
    db = state / "archive.sqlite3"
    if state.is_symlink() or state.is_junction() or not db.is_file():
        raise ValueError("此目录没有可更新的本地会话数据库。")
    readers = _make_readers(roots)
    with _directory_lock(state / "sync.lock"), closing(ArchiveStore(db)) as store:
        snapshots, _ = _gather(readers, InboxReader(state / "inbox"))
        return store.refresh_details(snapshots)


def _make_readers(roots: dict[str, Path]) -> dict:
    """用同一来源映射创建同步和索引重建共用的读取器。"""
    factories = {
        "chatgpt": ChatGPTReader,
        "codex": CodexReader,
        "antigravity": SourceReader,
        "antigravity-ide": SourceReader,
        "antigravity-cli": SourceReader,
        "claude-code": ClaudeReader,
        "gemini-cli": GeminiReader,
    }
    unknown = set(roots) - set(factories)
    if unknown:
        raise ValueError("存在无法识别的聊天来源。")
    return {name: factories[name](root.resolve()) for name, root in roots.items()}


def run(
    output: Path,
    *,
    once: bool = False,
    sources: dict[str, Path] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> int:
    """执行一次归档或持续检查。指定 sources 时，只读取明确传入的连接器。"""
    roots = default_sources() if sources is None else sources
    readers = _make_readers(roots)
    output = output.resolve()
    validate_destination(output, roots)

    with ExitStack() as stack:
        # 导入和后台遵循相同的加锁顺序，避免新旧同步进程同时发布 AI-ALL.txt。
        stack.enter_context(legacy_writer_guard(output))
        archive, state = _prepare(output)
        stack.enter_context(_directory_lock(state / "sync.lock"))
        inbox = InboxReader(state / "inbox")
        store = stack.enter_context(closing(ArchiveStore(state / "archive.sqlite3")))
        # 重启后从数据库重建发布稿，覆盖上次在提交后、发布前中断的情况。
        needs_export = True
        previous: dict[tuple[str, str], Transcript] = {}
        status = None
        try:
            style = read_embedded_style(archive)
        except (OSError, ValueError):
            style = ""
        while stop_requested is None or not stop_requested():
            snapshots, pending = _gather(readers, inbox)
            # 索引可能构造等值的新对象。内容未变时跳过写入，避免每秒重建单文件。
            changed = {key: value for key, value in snapshots.items() if previous.get(key) != value}
            failure = None
            published = False
            style_error = None
            try:
                latest_style = read_style(output)
            except (OSError, ValueError) as error:
                # 编辑中的文件暂不可读时，聊天同步继续使用最近的有效风格。
                style_error = type(error).__name__
            else:
                needs_export = needs_export or latest_style != style
                style = latest_style
            try:
                needs_export = store.update(changed) or needs_export
                previous = snapshots
                if needs_export or not archive.is_file():
                    store.export(archive, style=style)
                    needs_export = False
                    published = True
            except (OSError, sqlite3.Error) as error:
                # 保留现有归档。文件解锁或磁盘恢复后，下一轮会再尝试写入。
                failure = type(error).__name__

            conversations, messages = store.counts()
            current = {
                "conversation_count": conversations,
                "message_count": messages,
                "pending_by_source": pending,
                # 只有当前扫描实际发现聊天的来源才显示实时同步。
                "observed_sources": sorted({name for (name, _), chat in snapshots.items() if chat.messages}),
                "watching": not once,
                "export_error": failure,
                "style_error": style_error,
            }
            if published or status != current or not (state / STATUS_NAME).is_file():
                report = {**current, "updated_at_utc": datetime.now(UTC).isoformat()}
                data = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                try:
                    atomic_write(state / STATUS_NAME, (data,))
                except OSError:
                    # 状态文件只是进度记录，它被占用时同步进程仍然继续。
                    pass
                else:
                    status = current

            if once:
                return int(failure is not None or style_error is not None or any(pending.values()))
            time.sleep(INTERVAL_SECONDS)
    return 0


def report_error(error: Exception) -> int:
    """在命令行模式显示错误并返回退出码，窗口程序可以自行呈现异常。"""
    if sys.stderr is not None:
        print(str(error), file=sys.stderr)
    return 1
