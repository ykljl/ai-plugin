"""读取已归档的来源统计，并管理仅供桌面显示的账号标注。"""

from collections import Counter  # 标准库计数器，用于统计只有文本的旧版归档。
from contextlib import closing  # 标准库上下文工具，确保只读查询结束后释放数据库句柄。
from dataclasses import dataclass  # 标准库数据类，用于比较两次刷新的显示结果。
import json  # 标准库 JSON 模块，用于保存用户手动填写的名称。
from pathlib import Path  # 标准库路径对象，用于定位归档数据库和标注文件。
import sqlite3  # 标准库数据库模块，用于分组统计会话。

from .archive_setup import read_exported_messages  # 项目归档兼容模块，解析只有合并文本的文件夹。
from .platforms import PLATFORM_LABELS, platform_source  # 项目平台映射，用于聚合桌面版、IDE 与 CLI。
from .source import normalize_account  # 项目账号校验函数，供界面与连接器共同使用。
from .storage import ARCHIVE_NAME, SOURCE_LABELS, atomic_write  # 项目归档文件名、平台名和原子写入工具。


def observed_sources(output: Path) -> set[str]:
    """读后台最近一轮观测到的来源。旧版、单次扫描或损坏状态没有实时来源。"""
    path = _state_directory(output) / "status.json"
    if not path.is_file() or path.is_symlink() or path.is_junction():
        return set()
    with path.open("rb") as handle:
        report = json.loads(handle.read(256 * 1024))
    if not isinstance(report, dict) or report.get("watching") is not True:
        return set()
    observed = report.get("observed_sources", [])
    return {platform_source(name) for name in observed if isinstance(name, str)} if isinstance(observed, list) else set()


def pending_counts(output: Path) -> Counter:
    """汇总最近一轮待核对的来源数量，无状态的旧版归档返回空统计。"""
    counts = Counter()
    path = _state_directory(output) / "status.json"
    if path.is_symlink() or path.is_junction():
        return counts
    try:
        with path.open("rb") as handle:
            report = json.loads(handle.read(256 * 1024))
        pending = report.get("pending_by_source") if isinstance(report, dict) else None
        if isinstance(pending, dict):
            for name, count in pending.items():
                if type(count) is int and count > 0:
                    counts[platform_source(name)] += count
    except (OSError, ValueError, RecursionError):
        pass
    return counts


def sync_state(running: bool, has_archive: bool) -> str:
    """根据当前写入状态及既有会话选择一种界面状态。"""
    if running:
        return "实时同步中"
    return "已停止同步" if has_archive else "未同步"


@dataclass(frozen=True)
class SourceSummary:
    """一个平台的归档统计。空名称表示会话没有可用的账号标注。"""

    source: str
    accounts: tuple[tuple[str, int], ...]
    manual_names: tuple[str, ...]

    @property
    def platform(self) -> str:
        """优先使用内置平台名称，外部来源显示其配置的来源编号。"""
        return PLATFORM_LABELS.get(self.source, SOURCE_LABELS.get(self.source, self.source.removeprefix("inbox:")))


def _state_directory(output: Path) -> Path:
    """定位归档状态目录，并拒绝跳转到其他位置的链接。"""
    state = output / ".ai-plugin"
    if output.is_symlink() or output.is_junction() or state.is_symlink() or state.is_junction():
        raise OSError("共享文件夹及其状态目录必须是普通目录。")
    return state


def _manual_names(path: Path) -> dict[str, list[str]]:
    """读取平台到账号别名的映射。新目录无标注时使用空映射。"""
    if path.is_symlink() or path.is_junction():
        raise OSError("账号标注文件必须是普通文件。")
    try:
        with path.open("rb") as handle:
            data = handle.read(256 * 1024 + 1)
    except FileNotFoundError:
        return {}
    if len(data) > 256 * 1024:
        raise ValueError("账号标注文件过大。")
    content = json.loads(data)
    if not isinstance(content, dict) or any(not isinstance(names, list) for names in content.values()):
        raise ValueError("无法识别账号标注文件。")
    return {source: [normalize_account(name) for name in names] for source, names in content.items()}


def set_manual_names(output: Path, source: str, entry: str) -> None:
    """更新指定来源的显示名称。逗号分隔多个账号，清空输入则删除该来源的手动标注。"""
    path = _state_directory(output) / "accounts.json"
    source = platform_source(source)
    if entry.strip():
        names = list(dict.fromkeys(normalize_account(value) for value in entry.replace("，", ",").split(",")))
        if len(names) > 10:
            raise ValueError("每个平台最多标注 10 个账号。")
    else:
        names = []
    saved = _manual_names(path)
    # 编辑合并的平台时，把旧版各入口的标签一起折叠，清空也能删除旧标签。
    legacy_keys = [key for key in saved if key != source and platform_source(key) == source]
    for key in legacy_keys:
        del saved[key]
    if names:
        saved[source] = names
    else:
        previous = saved.pop(source, None)
        if previous is None and not legacy_keys:
            return
    payload = json.dumps(saved, ensure_ascii=False, indent=2).encode("utf-8")
    if len(payload) > 256 * 1024:
        raise ValueError("账号标注文件过大。")
    path.parent.mkdir(exist_ok=True)
    atomic_write(path, (payload,))


class SourceInventory:
    """优先查询 SQLite 的来源与账号统计，并缓存单文件归档的解析结果。"""

    def __init__(self) -> None:
        """初始化空缓存，切换路径或文本更新时重新扫描。"""
        self._text_signature: tuple[Path, int, int, int] | None = None
        self._text_counts: dict[str, list[tuple[str, int]]] = {}

    def read(self, output: Path | None, *, include_unaggregated: bool = False) -> tuple[SourceSummary, ...]:
        """读取一次平台及账号统计，来源界面也可显示尚未归档消息的平台。"""
        counts: dict[str, list[tuple[str, int]]] = {}
        manual: dict[str, list[str]] = {}
        if output:
            state = _state_directory(output)
            counts = self._database_counts(state / "archive.sqlite3") or self._portable_counts(output)
            manual = _manual_names(state / "accounts.json")
        folded_counts: dict[str, Counter] = {}
        for source, accounts in counts.items():
            folded_counts.setdefault(platform_source(source), Counter()).update(dict(accounts))
        folded_names: dict[str, list[str]] = {}
        for source, names in manual.items():
            folded_names.setdefault(platform_source(source), []).extend(names)
        order = list(folded_counts)
        if include_unaggregated:
            order.extend(platform_source(source) for source in (*SOURCE_LABELS, *PLATFORM_LABELS, *manual))
        summaries = (
            SourceSummary(source, tuple(sorted(folded_counts.get(source, {}).items())),
                          tuple(dict.fromkeys(folded_names.get(source, ()))))
            for source in dict.fromkeys(order)
        )
        return tuple(sorted(summaries, key=lambda item: item.platform.casefold()))

    def _database_counts(self, path: Path) -> dict[str, list[tuple[str, int]]]:
        """仅聚合有正文的会话。没有账号表的旧数据库会被视为账号未知。"""
        if path.is_symlink() or path.is_junction():
            raise OSError("归档数据库必须是普通文件。")
        if not path.is_file():
            return {}
        counts: dict[str, list[tuple[str, int]]] = {}
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "conversation_accounts" in tables:
                rows = db.execute("""
                    SELECT c.source, coalesce(a.account, ''), count(*)
                    FROM conversations AS c
                    LEFT JOIN conversation_accounts AS a USING (source, conversation_id)
                    WHERE c.message_count > 0
                    GROUP BY c.source, coalesce(a.account, '')
                    ORDER BY 1, 2
                """)
            else:
                rows = db.execute("""
                    SELECT source, '', count(*) FROM conversations WHERE message_count > 0 GROUP BY source
                """)
            for source, account, count in rows:
                counts.setdefault(source, []).append((account, count))
        return counts

    def _portable_counts(self, output: Path) -> dict[str, list[tuple[str, int]]]:
        """从已校验的共享文本统计去重后的会话编号，同一文件版本只解析一次。"""
        path = output / ARCHIVE_NAME
        try:
            attributes = path.stat()
            signature = (path, attributes.st_ino, attributes.st_size, attributes.st_mtime_ns)
            if signature != self._text_signature:
                sessions = {(source, identifier) for source, identifier, *_ in read_exported_messages(output)}
                counts = Counter(source for source, _ in sessions)
                self._text_counts = {source: [("", count)] for source, count in counts.items()}
                self._text_signature = signature
        except FileNotFoundError:
            self._text_signature = None
            self._text_counts = {}
        return self._text_counts
