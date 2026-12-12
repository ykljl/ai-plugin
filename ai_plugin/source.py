"""以只读方式读取 Google Antigravity 已经写入磁盘的聊天。"""

from dataclasses import dataclass, replace  # 标准库装饰器，为会话和文件快照生成初始化方法。
from datetime import datetime  # 标准库日期类型，用于比较带时区的消息时间。
import json  # 标准库 JSON 模块，用于逐行解析 Antigravity 的记录。
from pathlib import Path  # 标准库路径类型，用于组合和检查 Windows 路径。
import os  # 标准库操作系统模块，用于核对已打开文件的身份和修改时间。
import stat  # 标准库文件属性模块，用于识别普通文件、目录和重解析点。
from unicodedata import category, normalize  # 标准库字符分类，用于拒绝账号名称中的控制字符。
from uuid import UUID  # 标准库 UUID 类型，用于识别 Antigravity 会话目录和文件。

from .antigravity_index import read_antigravity_details  # 项目摘要读取器，按会话 ID 获取工作区和原标题。


_CHAT_ROLES = {"USER_INPUT": "user", "PLANNER_RESPONSE": "assistant"}
_FULL_NAME = "transcript_full.jsonl"
_REGULAR_NAME = "transcript.jsonl"


@dataclass(frozen=True)
class Transcript:
    """一个可导出的聊天，保存消息列表及实际读取的 JSONL 文件名。"""

    messages: list[dict]
    source_file: str
    account: str | None = None  # 来源明确提供账号时才填写，旧会话保持未知。
    project: str = ""  # 稳定的项目名或路径，缺失时由浏览器显示为未识别。
    title: str = ""  # 源应用提供的原标题，空值时使用第一条用户消息。
    models: tuple[str, ...] = ()  # 记录工具调用等没有可见文本的模型步骤。



def metadata_label(value: object, limit: int = 512) -> str:
    """取可显示的单行元数据。忽略不存在的值，限制长度并清理控制字符。"""
    if not isinstance(value, str):
        return ""
    text = "".join(" " if category(char).startswith("C") else char for char in value[:limit * 2])
    return text.strip()[:limit]


def conversation_title(value: object) -> str:
    """返回可显示的标题，修复可逆的 UTF-8 误解码，保留原生中文及其他语言。"""
    if not isinstance(value, str) or not value.strip():
        return ""
    # 修复前保留 Latin-1 的字节映射，一些 UTF-8 中文会落在 C1 控制字符区间。
    text = value[:4096]
    # GBK 误读后的文本往往也含汉字。要求存在常见误码特征、严格往返一致，
    # 同时还原出多个汉字；无法恢复的替换字符和问号不做猜测。
    for encoding in ("latin-1", "cp1252", "gbk"):
        if encoding == "gbk" and not any(char in text for char in "娴嬭浣犲鑱婂浼氳椤圭鏂囦涓鏍囬涔辩鐨鎴鍙鈥"):
            continue
        try:
            decoded = text.encode(encoding).decode("utf-8")
            if decoded.encode("utf-8").decode(encoding) != text:
                continue
        except UnicodeError:
            continue
        minimum = 2 if encoding == "gbk" else 1
        if sum(0x3400 <= ord(char) <= 0x9FFF for char in decoded) >= minimum:
            text = decoded
            break
    return normalize("NFC", metadata_label(text, 120))


def normalize_account(value: object) -> str:
    """校验显示账号。返回去掉首尾空白的名称，无效时报告错误。"""
    if not isinstance(value, str) or any(category(char).startswith("C") for char in value):
        raise ValueError("账号名称必须是可显示的文字。")
    name = value.strip()
    if not 1 <= len(name) <= 80:
        raise ValueError("账号名称长度须为 1 至 80 个字符。")
    return name


@dataclass(frozen=True)
class _Snapshot:
    """通过读前和读后一致性检查的结果，附带对比两个来源所需的信息。"""

    fingerprint: tuple[int, int, int, int]
    transcript: Transcript
    last_step: int
    last_message_step: int
    last_message_time: datetime | None


class _IncompleteFile(Exception):
    """文件尚未写完或读到时正被替换，延后到下一轮重试。"""


class _DamagedRecord(_IncompleteFile):
    """已完整换行的一条 JSON 记录损坏，携带读取前的指纹，不能与文件写入中混淆。"""

    def __init__(self, fingerprint: tuple[int, int, int, int]) -> None:
        """记录遇到坏行的文件版本，以便下次扫描跳过未变化的大文件。"""
        super().__init__()
        self.fingerprint = fingerprint


def _fingerprint(attributes: os.stat_result) -> tuple[int, int, int, int]:
    """按设备号、文件身份、纳秒修改时间和字节数识别同一版本的文件。"""
    return attributes.st_dev, attributes.st_ino, attributes.st_mtime_ns, attributes.st_size


def _is_reparse_point(attributes: os.stat_result) -> bool:
    """识别链路和 Windows junction，以免遍历会话根目录之外的数据。"""
    flags = getattr(attributes, "st_file_attributes", 0)
    return stat.S_ISLNK(attributes.st_mode) or bool(flags & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_real_directory(path: Path) -> bool:
    """只接受路径本身是普通目录，缺失时返回 False，其他 I/O 错误由调用方处理。"""
    try:
        attributes = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISDIR(attributes.st_mode) and not _is_reparse_point(attributes)


def _conversation_id(name: str) -> str | None:
    """返回规范的 UUID 会话编号，过滤非会话文件夹或其他文件名。"""
    try:
        normalized = str(UUID(name))
    except ValueError:
        return None
    return normalized if normalized == name.lower() else None


def _message_time(value: str | None) -> datetime | None:
    """将带时区的 ISO 8601 时间转换为可比较的日期对象。"""
    if value is None:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.tzinfo is not None else None


def _user_request_text(value: str) -> str:
    """从已识别的 Antigravity 封装中取出实际请求，旧版的纯文本直接返回。"""
    for newline in ("\n", "\r\n"):
        opening = f"<USER_REQUEST>{newline}"
        if not value.startswith(opening):
            continue
        # rpartition 从后面找边界，让用户正文可以原样引用同名标签。
        boundary = f"{newline}</USER_REQUEST>{newline}<ADDITIONAL_METADATA>"
        body, separator, metadata = value.removeprefix(opening).rpartition(boundary)
        if separator and "</ADDITIONAL_METADATA>" in metadata:
            return body
    return value


def _has_more_progress(candidate: _Snapshot, reference: _Snapshot) -> bool:
    """判断前者是否记录了更靠后的步骤或有证据表明聊天消息更新。"""
    progress = candidate.last_step, candidate.last_message_step
    reference_progress = reference.last_step, reference.last_message_step
    if progress != reference_progress:
        return progress > reference_progress
    return (
        candidate.fingerprint[2] > reference.fingerprint[2]
        and candidate.last_message_time is not None
        and reference.last_message_time is not None
        and candidate.last_message_time > reference.last_message_time
    )


class SourceReader:
    """扫描 Antigravity 根目录，缓存成功读取的聊天并在下一轮重试不完整文件。"""

    def __init__(self, root: Path) -> None:
        """接收 Antigravity 根目录，例如用户目录下的 `.gemini/antigravity`。"""
        self.root = root.expanduser()
        self._cache: dict[Path, _Snapshot] = {}
        self._enriched: dict[str, tuple[Transcript, str, str, Transcript]] = {}
        self._damaged: dict[Path, tuple[int, int, int, int]] = {}
        self._recoveries = {}

    def scan(self) -> tuple[dict[str, Transcript], list[str], list[str]]:
        """返回可导出的会话、缺少聊天记录的数据库编号、需要重试的会话编号。"""
        from .antigravity_recovery import PartialRecovery  # 项目损坏日志核验器，在源类型加载后再导入。

        transcripts: dict[str, Transcript] = {}
        pending: set[str] = set()
        missing: set[str] = set()
        known_ids = self._database_ids()
        brain = self.root / "brain"

        try:
            directories = list(brain.iterdir()) if _is_real_directory(brain) else []
        except OSError:
            return transcripts, [], sorted(known_ids)

        # 摘要数据库可在聊天日志不变时更新项目或标题，两类元数据独立扫描。
        details = read_antigravity_details(self.root)
        enriched = {}
        recoveries = {}
        current_paths: set[Path] = set()
        seen: set[str] = set()
        for directory in sorted(directories):
            identifier = _conversation_id(directory.name)
            if identifier is None:
                continue
            seen.add(identifier)
            generated = directory / ".system_generated"
            log_dir = generated / "logs"
            try:
                safe_log_dir = all(_is_real_directory(path) for path in (directory, generated, log_dir))
            except OSError:
                pending.add(identifier)
                continue
            if not safe_log_dir:
                if identifier in known_ids:
                    missing.add(identifier)
                continue

            # 完整版优先。只有普通版本明确记录了更靠后的步骤，才临时选用它。
            current: _Snapshot | None = None
            unstable_paths: list[Path] = []
            damaged = {}
            for name in (_FULL_NAME, _REGULAR_NAME):
                path = log_dir / name
                try:
                    # 只有同一文件版本仍有坏行时才跳过重复解析。客户端重写后自动恢复正常读取。
                    failed = self._damaged.get(path)
                    if failed is not None and path.is_file() and _fingerprint(path.lstat()) == failed:
                        raise _DamagedRecord(failed)
                    self._damaged.pop(path, None)
                    snapshot = self._read_snapshot(path)
                except _DamagedRecord as error:
                    self._damaged[path] = damaged[path] = error.fingerprint
                    current_paths.add(path)
                    unstable_paths.append(path)
                    continue
                except (OSError, _IncompleteFile):
                    current_paths.add(path)
                    unstable_paths.append(path)
                    continue
                if snapshot is None:
                    continue
                current_paths.add(path)
                if current is None or _has_more_progress(snapshot, current):
                    current = snapshot

            # 暂时不可读且曾经更靠前的文件，可能正由 Antigravity 重写。
            # 此时保留用户已有导出，避免用落后的另一个文件覆盖它。
            if unstable_paths:
                pending.add(identifier)
                for path in unstable_paths:
                    previous = self._cache.get(path)
                    if current is None or previous is None:
                        continue
                    if path.name == _FULL_NAME and not _has_more_progress(current, previous):
                        current = None
                    elif _has_more_progress(previous, current):
                        current = None
            raw = current.transcript if current is not None else None
            if len(damaged) == 2 and identifier in known_ids:
                # 既没有可读副本，也不是尾行未写完，才按步骤验证。保留 pending，不能将部分恢复视为完整。
                recovery = self._recoveries.get(identifier) or PartialRecovery()
                recoveries[identifier] = recovery
                raw = recovery.read(self.root, identifier, log_dir, damaged)
            if raw is not None:
                workspace, title = details.get(identifier, ("", ""))
                workspace = metadata_label(workspace) or raw.project
                title = conversation_title(title)
                cached = self._enriched.get(identifier)
                if cached and cached[0] is raw and cached[1:3] == (workspace, title):
                    entry = cached
                else:
                    entry = (raw, workspace, title, replace(raw, project=workspace, title=title))
                enriched[identifier] = entry
                transcripts[identifier] = entry[3]
            elif not unstable_paths and identifier in known_ids:
                missing.add(identifier)

        # 数据库可能先于 JSONL 文件出现；列出这类会话以区分同步覆盖率。
        missing.update(known_ids - seen)
        self._cache = {path: entry for path, entry in self._cache.items() if path in current_paths}
        self._damaged = {path: entry for path, entry in self._damaged.items() if path in current_paths}
        self._recoveries = recoveries
        self._enriched = enriched
        return transcripts, sorted(missing), sorted(pending)

    def _database_ids(self) -> set[str]:
        """只从普通 .db 或 .pb 文件名收集会话编号，不打开其二进制内容。"""
        storage = self.root / "conversations"
        try:
            files = list(storage.iterdir()) if _is_real_directory(storage) else []
        except OSError:
            return set()

        identifiers: set[str] = set()
        for path in files:
            if path.suffix.lower() not in (".db", ".pb"):
                continue
            identifier = _conversation_id(path.stem)
            if identifier is None:
                continue
            try:
                attributes = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(attributes.st_mode) and not _is_reparse_point(attributes):
                identifiers.add(identifier)
        return identifiers

    def _read_snapshot(self, path: Path) -> _Snapshot | None:
        """读取一个 JSONL 文件，确认完整后缓存。文件缺失或为链接时返回 None。"""
        try:
            attributes = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(attributes.st_mode) or _is_reparse_point(attributes):
            return None

        fingerprint = _fingerprint(attributes)
        cached = self._cache.get(path)
        if cached is not None and cached.fingerprint == fingerprint:
            return cached

        messages: list[dict] = []
        last_step = -1
        last_message_step = -1
        last_message_time = None
        found_record = False
        project = ""
        models: set[str] = set()

        # 以二进制模式迭代行，可以判断最后一行的换行符是否已经写完。
        with path.open("rb") as handle:
            if _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise _IncompleteFile
            for line_number, line in enumerate(handle):
                if not line.endswith(b"\n"):
                    raise _IncompleteFile
                if not line.strip():
                    continue
                try:
                    encoding = "utf-8-sig" if line_number == 0 else "utf-8"
                    record = json.loads(line.decode(encoding))
                except (ValueError, RecursionError) as error:
                    raise _DamagedRecord(fingerprint) from error
                if not isinstance(record, dict):
                    raise _DamagedRecord(fingerprint)
                found_record = True
                # 只采用日志明确提供的项目路径或名称。没有项目元数据时保留空值。
                if not project:
                    project = metadata_label(record.get("cwd")) or metadata_label(record.get("project"))

                # bool 是 int 的子类，直接检查类型可避免把 True 误当步骤编号 1。
                raw_index = record.get("step_index")
                step_index = raw_index if type(raw_index) is int else None
                if step_index is not None:
                    last_step = max(last_step, step_index)

                kind = record.get("type")
                model = metadata_label(record.get("model"), 100)
                if kind in ("PLANNER_RESPONSE", "MODEL") and model:
                    models.add(model)
                role = _CHAT_ROLES.get(kind) if isinstance(kind, str) else None
                text = record.get("content")
                if role is None or not isinstance(text, str):
                    continue
                if role == "user":
                    text = _user_request_text(text)
                if not text.strip():
                    continue

                raw_created_at = record.get("created_at")
                created_at = raw_created_at if isinstance(raw_created_at, str) else None
                message = {"role": role, "text": text, "created_at": created_at, "step_index": step_index}
                if role == "assistant" and model:
                    message["model"] = model
                truncated_fields = record.get("truncated_fields")
                if isinstance(truncated_fields, list) and "content" in truncated_fields:
                    message["truncated"] = True
                messages.append(message)

                # 只复制聊天正文和识别字段。工具参数、调试日志和媒体地址留在源文件中。
                if step_index is not None:
                    last_message_step = max(last_message_step, step_index)
                timestamp = _message_time(created_at)
                if timestamp is not None and (last_message_time is None or timestamp > last_message_time):
                    last_message_time = timestamp

            if not found_record or _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise _IncompleteFile

        # Antigravity 可能在读取中途原子替换整个文件，通过路径再核对一次文件身份。
        latest_attributes = path.lstat()
        if _is_reparse_point(latest_attributes) or _fingerprint(latest_attributes) != fingerprint:
            raise _IncompleteFile
        snapshot = _Snapshot(
            fingerprint, Transcript(messages, path.name, project=project, models=tuple(sorted(models))),
            last_step, last_message_step, last_message_time
        )
        self._cache[path] = snapshot
        return snapshot
