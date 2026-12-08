"""以只读方式读取 Claude Code 与 Gemini CLI 的可见聊天正文。"""

from dataclasses import dataclass  # Python 标准库装饰器，用于保存一次读取的文件版本。
from pathlib import Path  # Python 标准库路径类型，用于定位各应用的本机日志。
from typing import BinaryIO, Iterator  # Python 标准库类型，用于标注二进制文件与迭代器。
import json  # Python 标准库 JSON 解析器，用于读取快照和逐行事件。
import os  # Python 标准库系统接口，用于核对打开的文件是否仍是当前版本。
import stat  # Python 标准库文件属性模块，用于识别普通文件。

from .source import (  # 项目内的 Antigravity 读取模块，复用会话数据结构和通用文件检查。
    Transcript,
    _conversation_id,
    _fingerprint,
    _is_real_directory,
    _is_reparse_point,
    metadata_label,
)


_CLAUDE_INTERNAL_TEXT = (
    "<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>",
    "<session-start-hook>", "<system-reminder>", "<tick>", "<goal>",
    "<ide_opened_file>", "<ide_selection>", "[Request interrupted by user",
)
_GEMINI_ROLES = {"user": "user", "gemini": "assistant"}


class _IncompleteLog(Exception):
    """日志快照不完整，可以记录已从头部识别出的会话编号。"""

    def __init__(self, identifier: str | None = None) -> None:
        self.identifier = identifier


@dataclass(frozen=True)
class _FileVersion:
    """缓存已检查的文件属性，以及最近一次成功读取的聊天。"""

    fingerprint: tuple[int, int, int, int]
    identifier: str | None
    transcript: Transcript | None
    transcript_mtime: int
    pending: bool = False


def _identifier(value: object) -> str | None:
    """只接受规范 UUID 字符串，返回可安全用作输出名称的小写编号。"""
    return _conversation_id(value) if isinstance(value, str) else None


def _children(directory: Path) -> Iterator[Path]:
    """列出真实目录的子项。未安装的应用及其空目录无需报错。"""
    if _is_real_directory(directory):
        try:
            yield from directory.iterdir()
        except FileNotFoundError:
            # 应用刚完成迁移时目录可能在列举前消失，下一次扫描会看到新位置。
            return


def _jsonl(handle: BinaryIO) -> Iterator[dict]:
    """读取完整的 UTF-8 JSONL 行，发现半行或损坏时中止当前版本。"""
    for index, line in enumerate(handle):
        if not line.endswith(b"\n"):
            raise _IncompleteLog
        if index == 0:
            line = line.removeprefix(b"\xef\xbb\xbf")
        if not line.strip():
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise _IncompleteLog from exc
        if not isinstance(row, dict):
            raise _IncompleteLog
        yield row


def _message(role: str, text: str, timestamp: object, model: object = None) -> dict:
    """构造聊天消息，保留助手实际使用的模型。两个客户端均没有 Antigravity 步骤编号。"""
    message = {
        "role": role,
        "text": text,
        "created_at": timestamp if isinstance(timestamp, str) else None,
        "step_index": None,
    }
    if role == "assistant" and (label := metadata_label(model, 100)):
        message["model"] = label
    return message


class _LocalReader:
    """统一管理文件快照，具体客户端负责发现日志并解释消息。"""

    def __init__(self, root: Path) -> None:
        """接收客户端的配置根目录并初始化缓存，不修改任何源文件。"""
        self.root = root.expanduser()
        self._versions: dict[Path, _FileVersion] = {}

    def scan(self) -> tuple[dict[str, Transcript], list[str]]:
        """返回最近成功的聊天与等待重试的已知会话，保留上次完整快照。"""
        latest: dict[str, _FileVersion] = {}
        pending: set[str] = set()
        seen: set[Path] = set()
        if not _is_real_directory(self.root):
            self._versions.clear()
            return {}, []

        for path, hint in self._candidates():
            seen.add(path)
            previous = self._versions.get(path)
            try:
                version = self._read_file(path, hint, previous)
            except OSError:
                # 应用写入或重命名时可能暂时拿不到读取句柄，下一轮再检查。
                identifier = previous.identifier if previous and previous.identifier else hint
                if identifier is not None:
                    pending.add(identifier)
                version = previous
            if version is None or version.identifier is None:
                continue
            if version.pending:
                pending.add(version.identifier)
            if version.transcript is None:
                continue
            existing = latest.get(version.identifier)
            # 某些磁盘时间精度较低，迁移前后的同刻快照优先使用新版 JSONL。
            if existing is None or _version_rank(version) > _version_rank(existing):
                latest[version.identifier] = version

        # 只缓存仍存在的源文件。源侧清理不应由读取器删除已经归档的历史。
        self._versions = {path: version for path, version in self._versions.items() if path in seen}
        return {
            identifier: version.transcript
            for identifier, version in latest.items()
            if version.transcript is not None
        }, sorted(pending)

    def _read_file(self, path: Path, hint: str | None, previous: _FileVersion | None) -> _FileVersion | None:
        """核验源文件稳定性并更新缓存，失败时保存待重试状态和上一个快照。"""
        attributes = path.lstat()
        if not stat.S_ISREG(attributes.st_mode) or _is_reparse_point(attributes):
            self._versions.pop(path, None)
            return None
        fingerprint = _fingerprint(attributes)
        if previous is not None and previous.fingerprint == fingerprint:
            return previous

        with path.open("rb") as handle:
            if _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise OSError("文件在打开时发生变化。")
            try:
                identifier, messages, project = self._parse(handle, path, hint)
            except _IncompleteLog as error:
                # 旧正文和旧会话编号一起保留，避免换文件时把旧聊天写到新会话名下。
                identifier = (previous.identifier if previous else None) or error.identifier or hint
                version = _FileVersion(
                    fingerprint, identifier, previous.transcript if previous else None,
                    previous.transcript_mtime if previous else 0, True,
                )
            else:
                transcript = Transcript(messages, path.name, project=project) if identifier is not None else None
                version = _FileVersion(fingerprint, identifier, transcript, attributes.st_mtime_ns)

            # 同时验证已打开的句柄和原路径，覆盖原地追加和原子替换两种写法。
            current = path.lstat()
            if (
                _is_reparse_point(current)
                or _fingerprint(current) != fingerprint
                or _fingerprint(os.fstat(handle.fileno())) != fingerprint
            ):
                raise OSError("文件在读取时发生变化。")
        self._versions[path] = version
        return version


def _version_rank(version: _FileVersion) -> tuple[int, bool]:
    """按成功读取的修改时间比较快照，同刻时优先 JSONL。"""
    return version.transcript_mtime, bool(
        version.transcript and version.transcript.source_file.lower().endswith(".jsonl")
    )


class ClaudeReader(_LocalReader):
    """读取 Claude Code 项目目录中的主会话日志。"""

    def _candidates(self) -> Iterator[tuple[Path, str | None]]:
        """只检查项目下一级的 UUID 日志，跳过子代理目录和迁移备份。"""
        for project in _children(self.root / "projects"):
            for path in _children(project):
                if path.suffix.lower() == ".jsonl" and (identifier := _identifier(path.stem)) is not None:
                    yield path, identifier

    def _parse(self, handle: BinaryIO, path: Path, hint: str | None) -> tuple[str | None, list[dict], str]:
        """按源文件顺序提取普通用户与助手文本，并按事件 UUID 去重。"""
        messages: dict[str, dict] = {}
        project = ""
        for row in _jsonl(handle):
            role = row.get("type")
            if role not in ("user", "assistant") or any(row.get(flag) for flag in (
                "isMeta", "isSidechain", "isCompactSummary", "teamName", "toolUseResult",
            )):
                continue
            # 正常消息写有所属会话，匹配文件名后才读取，避免混入分支复制的其他日志。
            if _identifier(row.get("sessionId")) != hint:
                continue
            project = project or metadata_label(row.get("cwd"))
            message = row.get("message")
            if not isinstance(message, dict) or message.get("role") not in (None, role):
                continue
            content = message.get("content")
            if isinstance(content, str):
                parts = [content]
            elif isinstance(content, list):
                parts = [part["text"] for part in content if isinstance(part, dict)
                         and part.get("type") == "text" and isinstance(part.get("text"), str)]
            else:
                continue
            # CLI 自动插入的命令输出或编辑器提示可能也被存为用户文本。
            if role == "user":
                parts = [part for part in parts if not part.lstrip().startswith(_CLAUDE_INTERNAL_TEXT)]
            text = "\n".join(parts)
            event_id = _identifier(row.get("uuid"))
            if event_id is not None and text.strip():
                messages[event_id] = _message(role, text, row.get("timestamp"), message.get("model"))
        return hint, list(messages.values()), project


def _add_gemini_messages(records: object, messages: dict[str, dict]) -> None:
    """把 Gemini 快照中的有效记录加入按消息 ID 排列的字典。"""
    if isinstance(records, list):
        for record in records:
            if isinstance(record, dict) and isinstance(record.get("id"), str):
                messages[record["id"]] = record


def _apply_gemini_patch(patch: dict, messages: dict[str, dict]) -> None:
    """重放 Gemini 的正文更新、删除与排序，保留每个 ID 最新的可见版本。"""
    updates = patch.get("updates")
    changes = [patch]
    if isinstance(updates, list):
        changes.extend(update for update in updates if isinstance(update, dict))
    for change in changes:
        identifier = change.get("id")
        if isinstance(identifier, str) and identifier in messages:
            for field in ("content", "displayContent"):
                if field in change:
                    messages[identifier][field] = change[field]
    remove_ids = patch.get("removeIds")
    if isinstance(remove_ids, list):
        for identifier in remove_ids:
            if isinstance(identifier, str):
                messages.pop(identifier, None)
    order_ids = patch.get("orderIds")
    if isinstance(order_ids, list):
        order = dict.fromkeys(identifier for identifier in order_ids if isinstance(identifier, str))
        # 没有列入重排的旧消息仍在前面。将列出的消息取出再追加即可实现这一顺序。
        moved = {identifier: messages.pop(identifier) for identifier in order if identifier in messages}
        messages.update(moved)


def _gemini_text(content: object) -> str:
    """提取文字部分，跳过模型思考、函数调用、工具回应和附件。"""
    chunks = content if isinstance(content, list) else [content]
    text: list[str] = []
    for chunk in chunks:
        if isinstance(chunk, str):
            text.append(chunk)
        elif isinstance(chunk, dict) and not chunk.get("thought") and isinstance(chunk.get("text"), str):
            if not any(name in chunk for name in ("functionCall", "functionResponse", "inlineData", "fileData")):
                text.append(chunk["text"])
    return "".join(text)


def _gemini_messages(records: dict[str, dict]) -> list[dict]:
    """规范化 Gemini 的用户和助手消息，优先采用界面显示的文本。"""
    messages = []
    for record in records.values():
        kind = record.get("type")
        role = _GEMINI_ROLES.get(kind) if isinstance(kind, str) else None
        if role is None:
            continue
        display = record.get("displayContent")
        text = _gemini_text(display if display is not None else record.get("content"))
        if not text.strip() or (role == "user" and text.lstrip().startswith(("<session_context>", "<hook_context>"))):
            continue
        messages.append(_message(role, text, record.get("timestamp"), record.get("model")))
    return messages


class GeminiReader(_LocalReader):
    """读取 Gemini CLI 的旧版 JSON 和新版 JSONL 主会话记录。"""

    def _candidates(self) -> Iterator[tuple[Path, str | None]]:
        """检查各项目的 chats 目录，不递归进入子代理日志。"""
        for project in _children(self.root / "tmp"):
            if not _is_real_directory(project):
                continue
            for path in _children(project / "chats"):
                if path.name.startswith("session-") and path.suffix.lower() in (".json", ".jsonl"):
                    # 常见文件名只有 UUID 的短前缀，完整编号从日志元数据取得。
                    yield path, _identifier(path.stem.removeprefix("session-"))

    def _parse(self, handle: BinaryIO, path: Path, hint: str | None) -> tuple[str | None, list[dict], str]:
        """读取 JSON 快照或重放 JSONL 记录，返回首条元数据中的稳定会话编号。"""
        if path.suffix.lower() == ".json":
            try:
                snapshot = json.loads(handle.read().decode("utf-8-sig"))
            except (ValueError, RecursionError) as error:
                raise _IncompleteLog(hint) from error
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("messages"), list):
                raise _IncompleteLog(hint)
            identifier = _identifier(snapshot.get("sessionId"))
            if identifier is None or snapshot.get("kind") == "subagent":
                return None, [], ""
            messages: dict[str, dict] = {}
            _add_gemini_messages(snapshot["messages"], messages)
            project = metadata_label(snapshot.get("projectPath")) or metadata_label(snapshot.get("cwd"))
            return identifier, _gemini_messages(messages), project

        identifier = None
        project = ""
        records: dict[str, dict] = {}
        try:
            for row in _jsonl(handle):
                rewind = row.get("$rewindTo")
                patch = row.get("$patch")
                metadata = row.get("$set")
                if isinstance(rewind, str):
                    # 回退移除目标及之后的消息。目标不存在时，参考原客户端清空当前记录。
                    order = list(records)
                    cutoff = order.index(rewind) if rewind in records else 0
                    for message_id in order[cutoff:]:
                        del records[message_id]
                elif isinstance(patch, dict):
                    _apply_gemini_patch(patch, records)
                elif isinstance(metadata, dict):
                    if metadata.get("kind") == "subagent":
                        return None, [], ""
                    identifier = identifier or _identifier(metadata.get("sessionId"))
                    project = project or metadata_label(metadata.get("projectPath")) or metadata_label(metadata.get("cwd"))
                    if isinstance(metadata.get("messages"), list):
                        records.clear()
                        _add_gemini_messages(metadata["messages"], records)
                elif isinstance(row.get("id"), str):
                    records[row["id"]] = row
                elif "sessionId" in row:
                    if row.get("kind") == "subagent":
                        return None, [], ""
                    identifier = identifier or _identifier(row["sessionId"])
                    project = project or metadata_label(row.get("projectPath")) or metadata_label(row.get("cwd"))
                    _add_gemini_messages(row.get("messages"), records)
        except _IncompleteLog as error:
            raise _IncompleteLog(identifier or hint) from error
        if identifier is None:
            raise _IncompleteLog(hint)
        return identifier, _gemini_messages(records), project
