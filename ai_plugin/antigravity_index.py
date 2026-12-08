"""从 Antigravity 的只读会话摘要读取工作区，不读取聊天正文和二进制详情。"""

from contextlib import closing  # 标准库上下文工具，读取完及时释放 SQLite 连接。
import json  # 标准库 JSON 模块，解析 Antigravity 保存的工作区列表。
from pathlib import Path  # 标准库路径类型，用于定位摘要数据库。
import sqlite3  # 标准库 SQLite 模块，只读查询正式会话的有限列。
from urllib.parse import unquote, urlsplit  # 标准库 URI 工具，将文件 URI 转成可显示的工作区路径。


def _workspace(value: object) -> str:
    """把 Antigravity 的工作区文件 URI 转为 Windows 路径，仅用于归类和显示。"""
    if not isinstance(value, str) or len(value) > 4096:
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme != "file" or not parts.path or parts.query or parts.fragment:
        return ""
    path = unquote(parts.path)
    if parts.netloc and parts.netloc.casefold() != "localhost":
        return "//" + unquote(parts.netloc) + path
    if len(path) >= 3 and path[0] == "/" and path[2] == ":":
        return path[1].upper() + path[2:].replace("/", "\\")
    return path


def read_antigravity_details(root: Path) -> dict[str, tuple[str, str]]:
    """返回会话 ID 到工作区和原标题的映射。缺库、旧格式或暂时占用时降级为空字典。"""
    path = root / "conversation_summaries.db"
    if not path.is_file() or path.is_symlink() or path.is_junction():
        return {}
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            if db.execute("SELECT type FROM sqlite_schema WHERE name = 'conversation_summaries'").fetchone() != ("table",):
                return {}
            rows = db.execute("SELECT conversation_id, workspace_uris, title FROM conversation_summaries")
            result = {}
            for identifier, raw, title in rows:
                workspaces = []
                if isinstance(raw, str) and len(raw) <= 32768:
                    try:
                        paths = json.loads(raw)
                    except (ValueError, RecursionError):
                        paths = None
                    if isinstance(paths, list):
                        workspaces = sorted({name for item in paths if (name := _workspace(item))}, key=str.casefold)
                label = " | ".join(workspaces)
                if isinstance(identifier, str):
                    result[identifier.casefold()] = (label, title if isinstance(title, str) else "")
            return result
    except (OSError, sqlite3.Error):
        return {}
