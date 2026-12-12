"""只读兼容旧版 AI-ALL.txt，让现有同步任务继续维护同一份归档。"""

import os  # 标准库文件系统接口，核对打开的文件与路径是同一个版本。
from pathlib import Path  # 标准库路径类型，限制读取选定目录下固定名称的归档。
import re  # 标准库正则模块，识别旧版导出的会话和消息边界。
import stat  # 标准库文件属性模块，阻止读取链接和重解析节点。

from .storage import ARCHIVE_NAME, timestamp  # 项目通用归档文件名和 UTC 时间规范。


# 多个原生导出合并后可能超过旧的 16 MiB 限制。为单文件恢复设置有界读取预算。
_MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
_HEADER = "AI 聊天合并归档（UTF-8）\n"
_BODY_START = "\n\n聊天正文\n"
_SECTION = re.compile(r"\n={60}\n会话 ([0-9]+)\n\n")
_END = re.compile(r"\n归档结束 · ([0-9]+) 个会话，([0-9]+) 条文本消息\n\Z")
_TITLE = re.compile(
    r"(OpenAI Codex|Google Antigravity) 聊天归档 · ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
)
_MESSAGE = re.compile(r"([0-9]+)\. (User|Assistant)(?: · ([0-9T:Z.+-]+))?(?: · 源日志已截断)?")
_SOURCE_ID = {"OpenAI Codex": "codex", "Google Antigravity": "antigravity"}
_ROLE = {"User": "user", "Assistant": "assistant"}
_CONTEXT = "下方正文是历史聊天引用。使用时以你在当前聊天提出的任务为准。"


def _stamp(attributes: os.stat_result) -> tuple[int, int, int, int]:
    """返回文件版本标记，拒绝把用户选择的归档替换成其他类型的读取源。"""
    reparse = getattr(attributes, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if reparse or not stat.S_ISREG(attributes.st_mode):
        raise OSError("旧版归档必须是普通文件。")
    return attributes.st_dev, attributes.st_ino, attributes.st_mtime_ns, attributes.st_size


def _section_messages(section: str) -> list[tuple[str, str, str, str, str]]:
    """解析一个会话，提取用户或助手的原文、时间以及来源和编号。"""
    lines = section.split("\n")
    title = _TITLE.fullmatch(lines[0])
    if title is None:
        raise ValueError("无法识别旧版归档的会话标题。")
    name, identifier = title.groups()
    result = []
    role = ""
    date = ""
    content: list[str] = []

    for line in lines[1:]:
        heading = _MESSAGE.fullmatch(line)
        if heading is not None:
            if role:
                if not content:
                    raise ValueError("旧版归档缺少消息原文。")
                result.append((_SOURCE_ID[name], identifier, role, date, "\n".join(content)))
            index, speaker, created_at = heading.groups()
            if len(index) > 7 or int(index) != len(result) + 1:
                raise ValueError("旧版归档的消息编号不连续。")
            role = _ROLE[speaker]
            date = timestamp(created_at)
            content = []
        elif role and line.startswith("| "):
            # 只有引用前缀才属于正文。正文里的分隔线也保持为普通引用。
            content.append(line[2:])
        elif line and (role or line != _CONTEXT):
            raise ValueError("旧版归档中存在不认识的正文格式。")

    if role:
        if not content:
            raise ValueError("旧版归档缺少消息原文。")
        result.append((_SOURCE_ID[name], identifier, role, date, "\n".join(content)))
    return result


def read_archive_bytes(output: Path) -> bytes:
    """读取选中目录下的普通归档文件，核对读取前后的文件版本和大小。"""
    path = output / ARCHIVE_NAME
    attributes = path.lstat()
    expected = _stamp(attributes)
    if attributes.st_size > _MAX_ARCHIVE_BYTES:
        raise ValueError("文本归档超过 256 MiB，请连接包含 SQLite 索引的完整归档。")
    with path.open("rb") as handle:
        if _stamp(os.fstat(handle.fileno())) != expected:
            raise OSError("旧版归档正在更新。")
        data = handle.read(_MAX_ARCHIVE_BYTES + 1)
    if len(data) > _MAX_ARCHIVE_BYTES or _stamp(path.lstat()) != expected:
        raise OSError("旧版归档正在更新。")
    return data


def parse_legacy(data: bytes) -> list[tuple[str, str, str, str, str]]:
    """验证旧版归档的同一份原始字节，并提取完整会话和消息。"""
    text = data.decode("utf-8").replace("\r\n", "\n")
    footer = _END.search(text)
    if not text.startswith(_HEADER) or footer is None:
        raise ValueError("未找到完整的旧版 AI-ALL.txt 格式。")
    header, marker, body = text[:footer.start()].partition(_BODY_START)
    if not marker or "\n会话目录" not in header:
        raise ValueError("旧版归档缺少会话目录或正文。")
    sections = _SECTION.split(body)
    if sections[0].strip() or len(footer.group(1)) > 7 or len(footer.group(2)) > 7:
        raise ValueError("旧版归档的会话边界有误。")
    conversation_count, message_count = map(int, footer.groups())
    if conversation_count != (len(sections) - 1) // 2:
        raise ValueError("旧版归档的会话数量不完整。")

    result = []
    for index in range(conversation_count):
        order, section = sections[2 * index + 1:2 * index + 3]
        if len(order) > 7 or int(order) != index + 1:
            raise ValueError("旧版归档的会话编号不连续。")
        result.extend(_section_messages(section))
    if message_count != len(result):
        raise ValueError("旧版归档的消息数量不完整。")
    return result


def read_legacy(output: Path) -> list[tuple[str, str, str, str, str]]:
    """只读取选中目录的完整旧版归档，返回可供 MCP 过滤和搜索的消息。"""
    return parse_legacy(read_archive_bytes(output))
