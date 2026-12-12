"""codex_index.py 只读 Codex 会话标题与项目关联，不读取或改写聊天正文。"""

from contextlib import closing  # 标准库 contextlib 模块，在退出 with 时关闭 SQLite 连接。
import ntpath  # 标准库 Windows 路径模块，只整理分隔符和目录层级，不访问网络或磁盘。
from pathlib import Path, PureWindowsPath  # 标准库 pathlib 模块，区分数据库文件与纯路径运算。
import sqlite3  # 标准库 SQLite 接口，使用只读 URI 打开已有的 Codex 状态库。

from .platforms import chatgpt_project_key  # 项目 platforms 模块，在目录与会话中复用 ChatGPT 稳定编号。


def _project_key(value: object) -> str:
    """把表中的项目编号转为统一键。旧表可能存整数，BLOB 或异常文本不参与匹配。"""
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 500:
        return ""
    # 只有满足平台编号格式的同一个 ID 才能跨平台关联。两个项目同名不足以证明它们相同。
    return chatgpt_project_key(value) or "@codex/" + value


def _workspace(value: object) -> PureWindowsPath | None:
    """返回只用于比较的绝对 Windows 路径，排除相对路径和设备名称，保留原文供界面回退。"""
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    text = value.replace("/", "\\")
    # 同一文件夹可能分别以普通路径、长路径或 UNC 共享路径写入两张表。
    if text[:8].lower() == "\\\\?\\unc\\":
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    if text.startswith("\\\\.\\"):
        return None
    path = PureWindowsPath(ntpath.normpath(text))
    return path if path.is_absolute() else None


def _lookup_workspace(cwd: str, roots: dict[PureWindowsPath, set[str]]) -> str:
    """按目录边界从当前目录向上查找最近的项目。多个项目共用根目录时不猜归属。"""
    directory = _workspace(cwd)
    if directory is not None:
        for parent in (directory, *directory.parents):
            candidates = roots.get(parent)
            if candidates:
                # 最近的目录存在歧义时也不能退回上一级项目，否则会把消息计入另一个项目。
                return next(iter(candidates)) if len(candidates) == 1 else ""
    return ""


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    """读取指定普通表的字段，使用绑定参数，允许旧数据库缺表或缺列。"""
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
        return set()
    return {name for name, in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def codex_index(root: Path) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """返回会话编号到（标题，项目）及项目键到名称的映射。状态库不可用时仍允许日志同步。"""
    path = root / "state_5.sqlite"
    try:
        if not path.is_file() or path.is_symlink() or path.is_junction():
            return {}, {}
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            # 在同一个只读快照中读取三张表，避免客户端恰好切换项目时混用新旧记录。
            db.execute("BEGIN")
            names: dict[str, str] = {}
            roots: dict[PureWindowsPath, set[str]] = {}
            if {"id", "name"} <= _columns(db, "projects"):
                for identifier, name in db.execute("SELECT id, name FROM projects"):
                    key = _project_key(identifier)
                    if key and isinstance(name, str) and name.strip():
                        names[key] = name
            if {"project_id", "path"} <= _columns(db, "project_roots"):
                for identifier, folder in db.execute("SELECT project_id, path FROM project_roots"):
                    base = _workspace(folder)
                    key = _project_key(identifier)
                    if base is not None and key:
                        roots.setdefault(base, set()).add(key)

            columns = _columns(db, "threads")
            if "id" not in columns:
                return {}, names
            # SQL 中只拼接下列固定字段名，缺少的字段补 NULL，使标题与项目都能独立读取。
            fields = ", ".join(name if name in columns else "NULL" for name in ("title", "cwd", "project_id"))
            records = {}
            for identifier, title, cwd, project in db.execute(f"SELECT id, {fields} FROM threads"):
                if not isinstance(identifier, str) or not identifier:
                    continue
                cwd = cwd if isinstance(cwd, str) else ""
                # 明确指定了项目时不再从目录推断。找不到本地项目时展示原路径，避免错误关联。
                key = _lookup_workspace(cwd, roots) if project in (None, "") else _project_key(project)
                if key not in names and not key.startswith("@chatgpt/"):
                    key = ""
                records[identifier] = (title if isinstance(title, str) else "", key or cwd)
            return records, names
    except (OSError, sqlite3.Error):
        # 文件被客户端替换、临时锁定或损坏时，使用原始日志，下一轮再尝试读取状态库。
        return {}, {}
