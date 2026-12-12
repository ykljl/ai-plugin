"""读取独立的项目清单。项目即使暂时没有本地聊天，也可在平台侧栏显示。"""

from dataclasses import dataclass  # 标准库数据类，用于将项目编号和显示名称作为一条记录传递。
import json  # 标准库 JSON 模块，用于 ChatGPT 本地项目清单。
from pathlib import Path  # 标准库路径类型，限制清单读取位于归档状态目录。
from .platforms import chatgpt_project_key  # 项目平台模块，统一新快照与目录的项目编号。
from .source import conversation_title  # 项目标题清理工具，正确保留中文项目名称。
from .source_inventory import _state_directory  # 项目安全检查，拒绝异常归档目录。
from .storage import atomic_write  # 项目原子文件更新工具，供项目目录快照同步使用。


@dataclass(frozen=True)
class CatalogProject:
    """平台的稳定项目编号和用户可见名称。"""

    key: str
    name: str


def _chatgpt_projects(data: object) -> tuple[CatalogProject, ...]:
    """校验 ChatGPT 项目清单结构及编号；重复编号只保留后一次名称。"""
    if not isinstance(data, list):
        raise ValueError("无法识别 ChatGPT 项目清单。")
    projects: dict[str, CatalogProject] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        key = chatgpt_project_key(row.get("id"))
        name = conversation_title(row.get("name"))
        if key and name:
            projects[key] = CatalogProject(key, name)
    return tuple(projects.values())


def save_chatgpt_projects(output: Path, records: list[dict]) -> int:
    """原子保存已确认账号的项目清单，归档正文和其他来源数据不受影响。"""
    path = _state_directory(output) / "chatgpt-projects.json"
    projects = _chatgpt_projects(records)
    entries = [{"id": project.key.removeprefix("@chatgpt/"), "name": project.name} for project in projects]
    payload = json.dumps(entries, ensure_ascii=False, indent=2).encode("utf-8")
    if len(payload) > 1024 * 1024:
        raise ValueError("ChatGPT 项目清单过大。")
    path.parent.mkdir(exist_ok=True)
    atomic_write(path, (payload,))
    return len(entries)


def _saved_chatgpt_projects(path: Path) -> tuple[CatalogProject, ...]:
    """只读限定大小的清单。旧文件损坏或被占用时，不阻止同一入口浏览 Codex 本地会话。"""
    try:
        if not path.is_file() or path.is_symlink() or path.is_junction():
            return ()
        with path.open("rb") as handle:
            data = handle.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            return ()
        return _chatgpt_projects(json.loads(data))
    except (OSError, ValueError, RecursionError):
        # 这里只跳过本次读取，绝不以空清单覆盖已有项目文件。
        return ()


def projects_for_platform(output: Path, platform: str) -> tuple[CatalogProject, ...]:
    """按平台读取 Antigravity 配置，或合并 ChatGPT 项目快照与 Codex 状态库目录。"""
    if platform == "antigravity":
        from .antigravity_index import configured_projects  # 项目 Antigravity 本地项目读取器。
        from .app import default_sources  # 项目默认来源，仅用于定位本机 Antigravity 配置。

        root = default_sources()["antigravity"]
        return tuple(CatalogProject(key, conversation_title(name)) for key, name in configured_projects(root).items())
    if platform == "chatgpt":
        from .app import default_sources  # 项目 app 模块，按当前 Windows 用户配置定位来源。
        from .codex_index import codex_index  # 项目 codex_index 模块，获取与会话一致的项目键。

        saved = _saved_chatgpt_projects(_state_directory(output) / "chatgpt-projects.json")
        projects = {project.key: project for project in saved}
        _, names = codex_index(default_sources()["codex"])
        for key, name in names.items():
            # 稳定编号相同则保留已确认的 ChatGPT 清单名称，只有名称相同则独立展示。
            if key not in projects and (title := conversation_title(name)):
                projects[key] = CatalogProject(key, title)
        return tuple(projects.values())
    return ()
