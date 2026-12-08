"""从 Antigravity 的只读会话摘要读取工作区，不读取聊天正文和二进制详情。"""

from contextlib import closing  # 标准库上下文工具，读取完及时释放 SQLite 连接。
import json  # 标准库 JSON 模块，解析 Antigravity 保存的工作区列表。
from pathlib import Path  # 标准库路径类型，用于定位摘要数据库。
from uuid import UUID  # 标准库 UUID 类型，用于识别 Antigravity 的项目主键。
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


def _project_key(value: object) -> str:
    """校验 Antigravity 项目主键并加上命名空间，保留同名不同项目的区别。"""
    if not isinstance(value, str):
        return ""
    try:
        return "@antigravity/" + str(UUID(value))
    except ValueError:
        return ""


def configured_projects(root: Path) -> dict[str, str]:
    """从原应用项目配置读取全部已命名的项目，包含没有可归档聊天的项目。"""
    projects = {}
    for folder in (root.parent / "config" / "projects", root / "config" / "projects"):
        if not folder.is_dir() or any(path.is_symlink() or path.is_junction() for path in (folder, folder.parent)):
            continue
        try:
            candidates = tuple(folder.glob("*.json"))
        except OSError:
            continue
        for path in candidates:
            if path.is_symlink() or path.is_junction() or not path.is_file():
                continue
            try:
                with path.open("rb") as handle:
                    data = handle.read(256 * 1024 + 1)
                if len(data) > 256 * 1024:
                    continue
                project = json.loads(data.decode("utf-8-sig"))
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(project, dict) and (key := _project_key(project.get("id"))) == _project_key(path.stem):
                name = project.get("name")
                if key and isinstance(name, str) and name.strip():
                    projects[key] = name
    return projects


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
            columns = {column[1] for column in db.execute("PRAGMA table_info(conversation_summaries)")}
            known_projects = configured_projects(root) if "project_id" in columns else {}
            project_column = "project_id" if "project_id" in columns else "NULL"
            rows = db.execute(f"SELECT conversation_id, workspace_uris, title, {project_column} FROM conversation_summaries")
            result = {}
            for identifier, raw, title, project_id in rows:
                workspaces = []
                if isinstance(raw, str) and len(raw) <= 32768:
                    try:
                        paths = json.loads(raw)
                    except (ValueError, RecursionError):
                        paths = None
                    if isinstance(paths, list):
                        workspaces = sorted({name for item in paths if (name := _workspace(item))}, key=str.casefold)
                key = _project_key(project_id)
                label = key if key in known_projects else " | ".join(workspaces)
                if isinstance(identifier, str):
                    result[identifier.casefold()] = (label, title if isinstance(title, str) else "")
            return result
    except (OSError, sqlite3.Error):
        return {}
