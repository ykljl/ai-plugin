"""chatgpt_export.py 只读解析用户选定的 ChatGPT 原生导出，仅读取当前分支的可见文字。"""

from datetime import UTC, datetime  # 标准库 datetime 模块，把导出的 Unix 时间戳转成带时区的时间。
import json  # 标准库 json 模块，按文件解析 UTF-8 会话数组。
import os  # 标准库 os 模块，核对实际打开的文件与目录扫描时一致。
from pathlib import Path  # 标准库 pathlib 模块，限定读取选定目录的第一层文件。
import re  # 标准库 re 模块，限定文件名和会话编号，避免破坏单文件的分段格式。
import stat  # 标准库 stat 模块，拒绝 Windows 重解析点、管道等特殊文件。

from .platforms import chatgpt_project_key  # 项目 platforms 模块，把明确的项目编号转换为平台内稳定键。
from .source import Transcript, _fingerprint, _is_reparse_point, conversation_title, metadata_label  # 项目 source 模块，复用会话格式和文件安全检查。


# 明确限制单片和整批大小，避免错误选择其他大文件耗尽桌面进程内存。
_MAX_FILE = 128 * 1024 * 1024
_MAX_TOTAL = 512 * 1024 * 1024
_FILENAME = re.compile(r"conversations(?:-([0-9]{3,6}))?\.json", re.IGNORECASE)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
type _Signature = tuple[tuple[Path, tuple[int, int, int, int]], ...]


def _files(root: Path) -> _Signature:
    """列出一个整包文件或从 000 连续编号的分片，返回路径和文件版本，用于前后核对。"""
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
        raise ValueError("请选择解压后的普通 ChatGPT 导出目录。")
    result = {}
    total = 0
    for path in root.iterdir():
        match = _FILENAME.fullmatch(path.name)
        if match is None:
            continue
        index = int(match[1]) if match[1] else -1
        if index in result:
            raise ValueError("ChatGPT 导出中出现重复分片编号。")
        attributes = path.lstat()
        if not stat.S_ISREG(attributes.st_mode) or _is_reparse_point(attributes):
            raise ValueError("会话分片必须为普通文件。")
        total += attributes.st_size
        if attributes.st_size > _MAX_FILE or total > _MAX_TOTAL:
            raise ValueError("ChatGPT 导出过大。单片上限为 128 MiB，整批上限为 512 MiB。")
        result[index] = path, _fingerprint(attributes)
    if not result:
        raise ValueError("这里没有 conversations.json 或 conversations-000.json 等会话文件。")
    indices = sorted(result)
    if indices != [-1] and indices != list(range(len(indices))):
        raise ValueError("请将同一份导出的连续分片放在一起，勿混用整包和分片。")
    return tuple(result[index] for index in indices)


def _date(value: object) -> str | None:
    """将秒时间戳转为 UTC。缺失或无效时保留未知时间，禁止误填为导入时间。"""
    if type(value) not in (int, float):
        return None
    try:
        return datetime.fromtimestamp(value, UTC).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _visible(message: dict, default_model: str) -> dict | None:
    """只保留发给用户的可见对话和用户输入，跳过内部事件、工具调用、思考摘要和媒体指针。"""
    author = message.get("author")
    role = author.get("role") if isinstance(author, dict) else None
    content = message.get("content")
    metadata = message.get("metadata") or {}
    if (role not in ("user", "assistant") or message.get("recipient") not in (None, "all")
            or message.get("channel") not in (None, "final", "commentary")
            or not isinstance(metadata, dict) or metadata.get("is_visually_hidden_from_conversation")
            or not isinstance(content, dict) or content.get("content_type") not in ("text", "multimodal_text")):
        return None
    parts = content.get("parts")
    if not isinstance(parts, list):
        return None
    text = "\n".join(part for part in parts if isinstance(part, str))
    if not text.strip():
        return None
    # 拒绝孤立的 Unicode 代理字符，避免 SQLite 与 UTF-8 便携文件表示不一致。
    text.encode("utf-8")
    result = {"role": role, "text": text, "created_at": _date(message.get("create_time")), "step_index": None}
    if role == "assistant":
        model = metadata_label(metadata.get("model_slug"), 100) or default_model
        if model:
            result["model"] = model
    return result


def _conversation(row: object, filename: str) -> tuple[str, Transcript]:
    """从当前节点回溯到根，再反转为阅读顺序。每个节点最多访问一次，拒绝断链和环。"""
    if not isinstance(row, dict):
        raise ValueError("ChatGPT 会话结构错误。")
    identifier = row.get("conversation_id") or row.get("id")
    mapping = row.get("mapping")
    cursor = row.get("current_node")
    if (not isinstance(identifier, str) or not _IDENTIFIER.fullmatch(identifier)
            or not isinstance(mapping, dict) or not cursor):
        raise ValueError("会话缺少有效编号、消息树或当前节点。")
    seen = set()
    messages = []
    default_model = metadata_label(row.get("default_model_slug"), 100)
    while cursor is not None:
        if not isinstance(cursor, str) or cursor in seen or not isinstance(mapping.get(cursor), dict):
            raise ValueError("ChatGPT 当前对话分支出现断链或循环，请检查原始导出。")
        seen.add(cursor)
        node = mapping[cursor]
        message = node.get("message")
        if isinstance(message, dict) and (item := _visible(message, default_model)):
            messages.append(item)
        cursor = node.get("parent")
    messages.reverse()
    # 不同导出版本的项目字段不同。常规 GPT 编号、会话标题、同名文件夹都不能证明项目归属。
    project = (chatgpt_project_key(row.get("project_id")) or chatgpt_project_key(row.get("conversation_template_id"))
               or chatgpt_project_key(row.get("gizmo_id")))
    return identifier, Transcript(messages, filename, project=project, title=conversation_title(row.get("title")))


def _read(root: Path, files: _Signature) -> dict[str, Transcript]:
    """先在内存中校验所有分片，任意一片损坏都不提交本批内容。"""
    result = {}
    seen = set()
    for path, version in files:
        with path.open("rb") as handle:
            if _fingerprint(os.fstat(handle.fileno())) != version:
                raise OSError("会话文件正在更新，请稍后重试。")
            data = handle.read(version[3] + 1)
            if len(data) != version[3] or _fingerprint(os.fstat(handle.fileno())) != version:
                raise OSError("会话文件正在更新，请稍后重试。")
        rows = json.loads(data.decode("utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError("ChatGPT 会话文件应为 JSON 数组。")
        for row in rows:
            identifier, transcript = _conversation(row, path.name)
            if identifier in seen:
                raise ValueError("导出内含重复的会话编号，请仅选择一次导出的文件。")
            seen.add(identifier)
            if transcript.messages:
                result[identifier] = transcript
        del rows, data
    if _files(root) != files:
        raise OSError("导出目录正在更新，请稍后重试。")
    return result


def read_export(root: Path) -> dict[str, Transcript]:
    """只读预览指定目录，返回会话编号到可见文字的映射。此步骤不写共享文件夹。"""
    return _read(root, _files(root))


class ChatGPTReader:
    """仅在明确指定导出目录时读取它。连续扫描期间，文件版本未变就复用已校验的快照。"""

    def __init__(self, root: Path) -> None:
        """记录经过选择的来源目录，初始化空缓存。"""
        self.root = root
        self._files: _Signature = ()
        self._records: dict[str, Transcript] = {}

    def scan(self) -> tuple[dict[str, Transcript], list[str]]:
        """返回本次完整快照和空的待处理列表。上层会捕获解析错误并保留原归档。"""
        files = _files(self.root)
        if files != self._files:
            self._records = _read(self.root, files)
            self._files = files
        return self._records, []
