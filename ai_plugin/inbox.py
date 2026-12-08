"""读取用户选定目录下，由其他 AI 客户端写入的会话快照。"""

import json  # 标准库 JSON 解析模块，将接入协议的文本快照读为字典。
import os  # 标准库文件系统模块，在读取前后核对同一个打开的文件。
import re  # 标准库正则表达式模块，约束来源和会话编号的字符范围。
import stat  # 标准库文件属性模块，识别普通文件及 Windows 重解析点。
from dataclasses import dataclass  # 标准库数据类工具，记录已验证的文件版本和会话。
from datetime import datetime  # 标准库日期时间类，用来验证可选消息时间。
from pathlib import Path  # 标准库路径类型，检测并遍历接入目录。

from .platforms import chatgpt_project_key  # 项目平台模块，将 ChatGPT 快照关联到稳定项目编号。
from .source import Transcript, conversation_title, metadata_label, normalize_account  # 本项目统一会话类型，供同步器存入同一份归档。


_MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
_SOURCE_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_SESSION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_ROLES = ("user", "assistant")

# 会话键包含来源，保证不同 AI 使用相同编号时仍可分别归档。
type ConversationKey = tuple[str, str]
type _Fingerprint = tuple[int, int, int, int]
type _Freshness = tuple[int, str, str]


@dataclass(frozen=True)
class _Snapshot:
    """保存通过校验的会话及对应文件的身份、修改时间和大小。"""

    key: ConversationKey
    fingerprint: _Fingerprint
    transcript: Transcript


def _is_reparse_point(info: os.stat_result) -> bool:
    """返回路径是否指向链接或 Windows 重解析点，避免跳出目标接入目录。"""
    flags = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(flags & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _fingerprint(info: os.stat_result) -> _Fingerprint:
    """从文件状态提取设备、编号、纳秒级修改时间和字节数。"""
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def _decode_snapshot(data: bytes, name: str) -> tuple[ConversationKey, Transcript]:
    """将一份 UTF-8 快照校验并转换为会话键和归档消息。"""
    payload = json.loads(data.decode("utf-8-sig"))
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int:
        raise ValueError("无法识别快照结构。")
    if payload["schema_version"] != 1:
        raise ValueError("不支持的快照版本。")

    source = payload.get("source")
    identifier = payload.get("conversation_id")
    records = payload.get("messages")
    if not isinstance(source, str) or not _SOURCE_PATTERN.fullmatch(source):
        raise ValueError("无效的来源编号。")
    if not isinstance(identifier, str) or not _SESSION_PATTERN.fullmatch(identifier):
        raise ValueError("无效的会话编号。")
    if not isinstance(records, list):
        raise ValueError("消息必须是列表。")

    project = chatgpt_project_key(payload.get("project_id")) if source == "chatgpt" else ""
    project = project or metadata_label(payload.get("project"))
    title = conversation_title(payload.get("title"))
    default_model = metadata_label(payload.get("model"), 100)
    messages = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("消息必须是对象。")
        role = record.get("role")
        text = record.get("text")
        created_at = record.get("created_at")
        if role not in _ROLES or not isinstance(text, str):
            raise ValueError("消息角色或正文无效。")
        if created_at is not None:
            if not isinstance(created_at, str):
                raise ValueError("消息时间必须为 ISO 日期时间。")
            datetime.fromisoformat(created_at)

        # JSON 转义可以表示孤立代理字符。提前验证，防止坏输入阻断合并文件写入。
        text.encode("utf-8")
        message = {"role": role, "text": text, "created_at": created_at, "step_index": None}
        if role == "assistant" and (model := metadata_label(record.get("model"), 100) or default_model):
            message["model"] = model
        messages.append(message)

    # 账号由连接器声明，仅用于显示。可选字段让既有快照无需修改。
    account = normalize_account(payload["account"]) if "account" in payload else None
    return (source, identifier), Transcript(messages, name, account, project, title)


class InboxReader:
    """读取接入目录的 JSON 快照，按来源和原始会话编号去重。"""

    def __init__(self, root: Path) -> None:
        """保存接入目录，并初始化已验证的文件缓存和已发布的会话版本。"""
        self.root = root
        self._cache: dict[Path, _Snapshot] = {}
        self._published: dict[ConversationKey, _Freshness] = {}

    def scan(self) -> tuple[dict[ConversationKey, Transcript], list[str]]:
        """返回有效会话与需要重试的文件名。旧归档由上层数据库继续保留。"""
        try:
            root_info = self.root.lstat()
            if not stat.S_ISDIR(root_info.st_mode) or _is_reparse_point(root_info):
                return {}, ["inbox"]
            paths = [path for path in self.root.iterdir() if path.suffix.lower() == ".json"]
        except FileNotFoundError:
            return {}, []
        except OSError:
            return {}, ["inbox"]

        cache: dict[Path, _Snapshot] = {}
        winners: dict[ConversationKey, tuple[_Freshness, Transcript]] = {}
        pending = []
        for path in paths:
            previous = self._cache.get(path)
            try:
                snapshot = self._read_snapshot(path, previous)
            except (OSError, ValueError, RecursionError):
                pending.append(path.name)
                if previous is not None:
                    cache[path] = previous
                continue

            cache[path] = snapshot
            # 两份快照修改时间相同时也固定顺序，避免竞争输入来回覆盖归档。
            freshness = (snapshot.fingerprint[2], path.name.casefold(), path.name)
            current = winners.get(snapshot.key)
            if current is None or freshness > current[0]:
                winners[snapshot.key] = freshness, snapshot.transcript

        # 写入方可以替换目录中的文件，但扫描期间接入目录自身必须一直是同一个普通目录。
        try:
            current_root = self.root.lstat()
        except OSError:
            return {}, ["inbox"]
        if (not stat.S_ISDIR(current_root.st_mode) or _is_reparse_point(current_root)
                or _fingerprint(current_root)[:2] != _fingerprint(root_info)[:2]):
            return {}, ["inbox"]

        self._cache = cache
        result = {}
        for key, (freshness, transcript) in winners.items():
            previous = self._published.get(key)
            if previous is None or freshness >= previous:
                result[key] = transcript
                self._published[key] = freshness
        return result, sorted(pending)

    def _read_snapshot(self, path: Path, cached: _Snapshot | None) -> _Snapshot:
        """只读取大小受限且读取期间保持不变的普通 UTF-8 文件。"""
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
            raise OSError("接入文件应为普通文件。")
        if info.st_size > _MAX_SNAPSHOT_BYTES:
            raise ValueError("接入文件超过大小上限。")

        fingerprint = _fingerprint(info)
        if cached is not None and cached.fingerprint == fingerprint:
            return cached

        with path.open("rb") as handle:
            if _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise OSError("接入文件正在更新。")
            data = handle.read(_MAX_SNAPSHOT_BYTES + 1)
            if len(data) != info.st_size or _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise OSError("接入文件正在更新。")

        current = path.lstat()
        if _is_reparse_point(current) or _fingerprint(current) != fingerprint:
            raise OSError("接入文件正在更新。")
        key, transcript = _decode_snapshot(data, path.name)
        return _Snapshot(key, fingerprint, transcript)
