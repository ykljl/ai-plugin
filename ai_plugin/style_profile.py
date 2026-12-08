"""管理归档文件夹内可移植的对话风格档案。"""

import os  # 标准库文件接口，校验路径和打开的句柄指向同一个文件。
from pathlib import Path  # 标准库路径类型，读取共享文件夹内固定的文件。
import stat  # 标准库文件属性模块，避免读取符号链接和重解析点。


STYLE_NAME = "AI-STYLE.md"
STYLE_LIMIT = 32 * 1024
STYLE_START = "个人风格档案（用户编写）"
STYLE_END = "个人风格档案结束"
ARCHIVE_HEADER = "AI-Plugin · AI 聊天合并归档（UTF-8）"
_TEMPLATE = "# 我的对话风格\n\n## 语言与语气\n\n## 详略与排版\n\n## 各 AI 平台的自定义指令\n"


def _open_regular(path: Path):
    """打开普通文件。由调用者关闭句柄，缺失和不可读时保留文件系统错误。"""
    attributes = path.lstat()
    if not stat.S_ISREG(attributes.st_mode) or getattr(attributes, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("风格档案路径必须是普通文件。")
    handle = path.open("rb")
    try:
        opened = os.fstat(handle.fileno())
        if (attributes.st_dev, attributes.st_ino) != (opened.st_dev, opened.st_ino):
            raise OSError("风格档案正在替换。")
    except BaseException:
        handle.close()
        raise
    return handle


def read_embedded_style(archive: Path) -> str:
    """从单文件备份的开头恢复风格档案，仅读取该段的有限字节。"""
    try:
        with _open_regular(archive) as handle:
            if handle.readline(256).decode("utf-8").rstrip("\r\n") != ARCHIVE_HEADER:
                return ""
            if handle.readline(256).decode("utf-8").rstrip("\r\n") != STYLE_START:
                return ""
            # 每行的引用前缀会扩大导出体积。预算包括原文和这些标记。
            budget = 4 * STYLE_LIMIT + 256
            lines = []
            while budget > 0:
                line = handle.readline(budget + 1)
                budget -= len(line)
                if budget < 0 or not line.endswith(b"\n"):
                    break
                text = line.decode("utf-8").rstrip("\r\n")
                if text == STYLE_END:
                    return "\n".join(lines)
                if not text.startswith("| "):
                    break
                lines.append(text[2:])
    except FileNotFoundError:
        return ""
    raise ValueError("归档开头的风格档案不完整。")


def read_style(directory: Path) -> str:
    """读取本机可编辑的风格档案，只有单文件备份时从其开头恢复。"""
    try:
        with _open_regular(directory / STYLE_NAME) as handle:
            data = handle.read(STYLE_LIMIT + 1)
    except FileNotFoundError:
        return read_embedded_style(directory / "AI-ALL.txt")
    if len(data) > STYLE_LIMIT:
        raise ValueError("风格档案超过 32 KiB。")
    return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def editable_style(directory: Path) -> Path:
    """为用户打开可编辑文件，先利用同一归档中的风格内容恢复副本。"""
    path = directory / STYLE_NAME
    try:
        with _open_regular(path):
            return path
    except FileNotFoundError:
        text = read_embedded_style(directory / "AI-ALL.txt") or _TEMPLATE
    try:
        # 排他创建，避免同时打开两次覆盖先创建的内容。
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError:
        with _open_regular(path):
            pass
    return path
