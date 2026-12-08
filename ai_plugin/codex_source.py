"""读取本机 Codex 聊天记录中已完成、可见的用户消息和助手回复。"""

from dataclasses import dataclass, field, replace  # 标准库数据类工具，用于保存位置及复制事务中的读取状态。
from io import BufferedReader  # 标准库缓冲读取器，用于逐行读取 Zstandard 解压流。
import json  # 标准库 JSON 模块，用于解析 Codex 的 JSONL 事件。
import os  # 标准库文件系统模块，用于核对打开文件的身份和大小。
from pathlib import Path  # 标准库路径类型，用于扫描本机和归档会话。
import re  # 标准库正则模块，用于识别 Codex 的会话文件名。
import stat  # 标准库文件属性模块，用于只接受普通文件。
from typing import BinaryIO, Iterator  # 标准库类型，用于标注二进制文件和文件路径迭代器。

from .source import (  # 本项目源读取模块，复用同步记录格式和文件安全检查。
    Transcript,
    _conversation_id,
    _fingerprint,
    _is_real_directory,
    _is_reparse_point,
    metadata_label,
)


_ROLLOUT_NAME = re.compile(
    r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(?P<id>[0-9a-f-]{36})"
    r"(?:_(?P<alternate>[0-9a-f-]{36}))?\.jsonl(?P<compressed>\.zst)?$",
    re.IGNORECASE,
)
_MODERN_ROLES = {"UserMessage": "user", "AgentMessage": "assistant"}
_LEGACY_ROLES = {"user_message": "user", "agent_message": "assistant"}
_VISIBLE_PHASES = (None, "commentary", "final_answer")
# 许多行是工具输出或内部事件。先按字节筛选，再解析可能属于聊天的行。
_CHAT_MARKERS = (b'"session_meta"', b'"item_completed"', b'"user_message"',
                 b'"agent_message"', b'"task_started"', b'"turn_started"', b'"turn_context"')
_CHECK_BYTES = 256


@dataclass
class _Message:
    """保留消息原始顺序和来源，用于识别同轮出现的新旧两种事件。"""

    data: dict
    modern: bool
    turn_id: str | None


@dataclass
class _Rollout:
    """记录上次确认的字节位置、会话类型以及可见消息。"""

    fingerprint: tuple[int, int, int, int] | None = None
    offset: int = 0
    start: bytes = b""
    boundary: bytes = b""
    accepted: bool | None = None
    identifier: str | None = None
    history_mode: str | None = None
    current_turn: str | None = None
    project: str = ""
    current_model: str = ""
    model_turn: str | None = None
    records: list[_Message] = field(default_factory=list)
    item_ids: set[str] = field(default_factory=set)
    transcript: Transcript | None = None
    pending: bool = False


def _matches_prefix(handle: BinaryIO, offset: int, first: bytes, boundary: bytes) -> bool:
    """核对已读起点和结尾，避免在覆盖或截断后的文件里从旧位置继续读。"""
    handle.seek(0)
    if handle.read(len(first)) != first:
        return False
    handle.seek(offset - len(boundary))
    return handle.read(len(boundary)) == boundary


def _visible_text(item: dict) -> str:
    """拼接聊天中的文本片段，跳过图像、附件地址和其他内容类型。"""
    fragments = item.get("content")
    if not isinstance(fragments, list):
        return ""
    parts = []
    for fragment in fragments:
        if isinstance(fragment, dict) and fragment.get("type") in ("text", "Text"):
            text = fragment.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


class CodexReader:
    """扫描本机 Codex 主会话，按文件追加位置读取新的可见聊天事件。"""

    def __init__(self, root: Path) -> None:
        """接收 Codex 根目录，例如用户目录下的 `.codex`。"""
        self.root = root.expanduser()
        self._files: dict[Path, _Rollout] = {}

    def scan(self) -> tuple[dict[str, Transcript], list[str]]:
        """返回可同步的聊天与待重试的会话编号，优先选择活动记录。"""
        conversations: dict[str, Transcript] = {}
        pending: set[str] = set()
        observed: set[Path] = set()
        for folder in ("sessions", "archived_sessions"):
            for path, identifiers, compressed in self._rollouts(self.root / folder):
                observed.add(path)
                if all(identifier in conversations for identifier in identifiers):
                    continue
                try:
                    state = self._read(path, identifiers, compressed)
                except OSError:
                    pending.add(identifiers[0])
                    continue
                if state is None or state.accepted is False:
                    continue
                if state.pending:
                    pending.add(state.identifier or identifiers[0])
                if state.identifier is not None and state.transcript is not None:
                    conversations.setdefault(state.identifier, state.transcript)

        self._files = {path: state for path, state in self._files.items() if path in observed}
        return conversations, sorted(pending)

    def _rollouts(self, directory: Path) -> Iterator[tuple[Path, tuple[str, ...], bool]]:
        """按日期目录寻找普通和压缩日志，跳过链接和 Windows 重解析目录。"""
        try:
            if not _is_real_directory(directory):
                return
            children = sorted(directory.iterdir())
        except OSError:
            return

        for path in children:
            match = _ROLLOUT_NAME.fullmatch(path.name)
            if match is not None:
                identifier = _conversation_id(match.group("id"))
                if identifier is None:
                    continue
                alternate = match.group("alternate")
                if alternate is None:
                    yield path, (identifier,), bool(match.group("compressed"))
                elif match.group("compressed"):
                    alternate_id = _conversation_id(alternate)
                    if alternate_id is not None:
                        yield path, (identifier, alternate_id), True
            else:
                yield from self._rollouts(path)

    def _read(self, path: Path, identifiers: tuple[str, ...], compressed: bool) -> _Rollout | None:
        """读取观测大小以内完整的行，并在下一轮从未写完的行开始重试。"""
        attributes = path.lstat()
        if not stat.S_ISREG(attributes.st_mode) or _is_reparse_point(attributes):
            return None
        fingerprint = _fingerprint(attributes)
        previous = self._files.get(path)
        if previous is not None and previous.fingerprint == fingerprint:
            return previous
        if compressed:
            return self._read_compressed(path, identifiers, fingerprint)

        size = attributes.st_size
        with path.open("rb") as handle:
            opened = _fingerprint(os.fstat(handle.fileno()))
            if opened[:2] != fingerprint[:2] or opened[3] < size:
                raise OSError("Codex 会话文件正在替换")
            # 对同一文件只读取新增数据。如果长度不增而修改时间变了，从头验证文件。
            state = _Rollout()
            if previous is not None and previous.fingerprint is not None:
                if (previous.fingerprint[:2] == fingerprint[:2]
                        and size > previous.fingerprint[3]
                        and _matches_prefix(handle, previous.offset, previous.start, previous.boundary)):
                    state = replace(previous, records=previous.records.copy(), item_ids=previous.item_ids.copy())

            start_offset = state.offset
            before_count = len(state.records)
            before_project = state.project
            handle.seek(start_offset)
            incomplete = False
            while handle.tell() < size and state.accepted is not False:
                line = handle.readline(size - handle.tell())
                if not line.endswith(b"\n"):
                    incomplete = True
                    break
                if not self._parse_line(line, state, identifiers):
                    incomplete = True
                    break
                state.offset = handle.tell()

            latest = path.lstat()
            latest_id = _fingerprint(latest)
            if (_is_reparse_point(latest) or latest_id[:2] != fingerprint[:2] or latest_id[3] < size
                    or (latest_id[3] == size and latest_id != fingerprint)):
                # 读到的数据不再属于当前版本，下一轮从头验证新文件。
                self._files.pop(path, None)
                raise OSError("Codex 会话文件正在替换")

            handle.seek(0)
            state.start = handle.read(min(_CHECK_BYTES, state.offset))
            boundary_start = max(0, state.offset - _CHECK_BYTES)
            handle.seek(boundary_start)
            state.boundary = handle.read(state.offset - boundary_start)

        state.fingerprint = fingerprint
        state.pending = incomplete or state.accepted is None
        if state.accepted and (state.transcript is None or len(state.records) != before_count or state.project != before_project):
            state.transcript = self._build_transcript(state, path.name)
        self._files[path] = state
        return state

    def _read_compressed(self, path: Path, identifiers: tuple[str, ...],
                         fingerprint: tuple[int, int, int, int]) -> _Rollout:
        """直接解压到内存缓冲区重新扫描，原始归档不会复制为额外的明文文件。"""
        try:
            import zstandard  # 第三方 zstandard 包，仅在读取压缩会话时加载。
        except ImportError as error:
            raise OSError("读取压缩会话需要 zstandard") from error

        state = _Rollout()
        try:
            with path.open("rb") as handle:
                if _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                    raise OSError("Codex 压缩会话文件正在替换")
                stream = zstandard.ZstdDecompressor().stream_reader(handle, read_across_frames=True)
                with BufferedReader(stream) as reader:
                    for line in reader:
                        if not line.endswith(b"\n") or not self._parse_line(line, state, identifiers):
                            state.pending = True
                            break
                        if state.accepted is False:
                            break
        except zstandard.ZstdError as error:
            raise OSError("Codex 压缩会话内容不完整") from error

        latest = path.lstat()
        if _is_reparse_point(latest) or _fingerprint(latest) != fingerprint:
            raise OSError("Codex 压缩会话文件正在替换")
        state.fingerprint = fingerprint
        state.pending = state.pending or state.accepted is None
        if state.accepted and not state.pending:
            state.transcript = self._build_transcript(state, path.name)
        self._files[path] = state
        return state

    def _parse_line(self, line: bytes, state: _Rollout, identifiers: tuple[str, ...]) -> bool:
        """识别首行归属与可见事件。返回 False 表示该记录未能完整识别。"""
        if not line.strip():
            return True
        if state.accepted is not None and not any(marker in line for marker in _CHAT_MARKERS):
            return True
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return False
        if not isinstance(row, dict):
            return False
        payload = row.get("payload")

        if state.accepted is None:
            if row.get("type") != "session_meta" or not isinstance(payload, dict):
                state.accepted = False
                return True
            # Fork 日志可能带有父会话的旧元数据。只采用与文件名匹配的首条会话头。
            source = payload.get("source")
            thread_source = payload.get("thread_source")
            raw_id = payload.get("id")
            identifier = _conversation_id(raw_id) if isinstance(raw_id, str) else None
            state.accepted = (
                identifier in identifiers
                and not payload.get("parent_thread_id")
                and not (isinstance(source, dict) and "subagent" in source)
                and source != "subagent"
                and thread_source not in ("subagent", "guardian_review")
            )
            state.identifier = identifier if state.accepted else None
            state.history_mode = payload.get("history_mode")
            state.project = metadata_label(payload.get("cwd"))
            return True

        if row.get("type") == "turn_context" and isinstance(payload, dict):
            # 每轮上下文记录该轮真实使用的模型，同一会话切换模型时分别归类。
            turn = payload.get("turn_id")
            state.model_turn = turn if isinstance(turn, str) else state.current_turn
            state.current_model = metadata_label(payload.get("model"), 100)
            state.project = state.project or metadata_label(payload.get("cwd"))
            return True

        if row.get("type") != "event_msg" or not isinstance(payload, dict):
            return True
        event_type = payload.get("type")
        turn = payload.get("turn_id")
        turn_id = turn if isinstance(turn, str) else state.current_turn
        if event_type in ("task_started", "turn_started"):
            state.current_turn = turn_id
            return True

        timestamp = row.get("timestamp")
        timestamp = timestamp if isinstance(timestamp, str) else None
        if event_type == "item_completed" and state.identifier is not None:
            self._append_item(state, payload, state.identifier, turn_id, timestamp)
        elif state.history_mode != "paginated" and isinstance(event_type, str) and event_type in _LEGACY_ROLES:
            phase = payload.get("phase")
            text = payload.get("message")
            if phase in _VISIBLE_PHASES and isinstance(text, str) and text.strip():
                role = _LEGACY_ROLES[event_type]
                message = {"role": role, "text": text, "created_at": timestamp, "step_index": None}
                if role == "assistant" and state.current_model and state.model_turn == turn_id:
                    message["model"] = state.current_model
                state.records.append(_Message(message, False, turn_id))
        return True

    def _append_item(self, state: _Rollout, payload: dict, identifier: str,
                     turn_id: str | None, timestamp: str | None) -> None:
        """收集 UI 完成事件中的聊天正文，忽略来自别的会话的项目和重复事件。"""
        item = payload.get("item")
        if not isinstance(item, dict):
            return
        event_thread = payload.get("thread_id")
        if event_thread is not None and (not isinstance(event_thread, str) or _conversation_id(event_thread) != identifier):
            return
        kind = item.get("type")
        role = _MODERN_ROLES.get(kind) if isinstance(kind, str) else None
        if role is None or item.get("phase") not in _VISIBLE_PHASES:
            return
        text = _visible_text(item)
        if not text.strip():
            return

        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            if item_id in state.item_ids:
                return
            state.item_ids.add(item_id)
        message = {"role": role, "text": text, "created_at": timestamp, "step_index": None}
        if role == "assistant" and state.current_model and state.model_turn == turn_id:
            message["model"] = state.current_model
        state.records.append(_Message(message, True, turn_id))

    def _build_transcript(self, state: _Rollout, filename: str) -> Transcript | None:
        """按原始顺序导出聊天。同轮同角色有新式事件时，优先保留新式事件。"""
        modern = {(record.turn_id, record.data["role"]) for record in state.records if record.modern}
        messages = [record.data for record in state.records
                    if record.modern or (record.turn_id, record.data["role"]) not in modern]
        return Transcript(messages, filename, project=state.project) if messages else None
