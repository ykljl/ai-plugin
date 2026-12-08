"""用合成数据验证目录检测、旧归档导入和并发写入保护。"""

from contextlib import closing  # 标准库上下文工具，确保测试数据库及时关闭。
import hashlib  # 标准库哈希模块，定位由内容命名的原文备份。
import msvcrt  # Windows 标准库，模拟旧同步器持有的字节锁。
from pathlib import Path  # 标准库路径类型，组织测试目录。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，仅在项目下创建测试文件。
import unittest  # 标准库测试框架，检查归档内容和取消时的文件状态。
from unittest.mock import patch  # 标准库模拟工具，复现文本导出中断。

from ai_plugin.archive_setup import FolderInspection, LegacySyncActiveError, inspect_folder, prepare_confirmed
from ai_plugin.source import Transcript  # 项目会话结构，模拟之后到达的客户端快照。
from ai_plugin.storage import ARCHIVE_NAME, ArchiveStore  # 项目归档数据库和文件名。


_PROJECT = Path(__file__).resolve().parents[1]
_IDENTIFIER = "aa86ae7d-6d86-4be4-9cdf-9e973393daf3"
_KEY = "codex", _IDENTIFIER
_DATE = "2026-11-28T12:00:00+00:00"


def _legacy_export() -> bytes:
    """生成一份可验证的旧版归档，以 CRLF 测试备份的逐字节一致性。"""
    lines = [
        "AI 聊天合并归档（UTF-8）",
        "",
        "会话目录",
        "1. OpenAI Codex",
        "",
        "聊天正文",
        "",
        "=" * 60,
        "会话 1",
        "",
        f"OpenAI Codex 聊天归档 · {_IDENTIFIER}",
        "",
        f"1. User · {_DATE}",
        "| 重复一次",
        "",
        f"2. User · {_DATE}",
        "| 重复一次",
        "",
        f"3. Assistant · {_DATE}",
        "| 历史回复",
        "",
        "归档结束 · 1 个会话，3 条文本消息",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8")


def _message(text: str, role: str = "user") -> dict:
    """创建一条确定性的消息，时间与旧版快照中导出的时间一致。"""
    return {"role": role, "text": text, "created_at": _DATE, "step_index": None}


class ArchiveSetupTests(unittest.TestCase):
    def setUp(self):
        """为每个测试分配独立目录，结束时自动移除合成数据。"""
        temp = TemporaryDirectory(dir=_PROJECT / "tests")
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name)

    def test_empty_and_foreign_folders_are_not_modified(self):
        """检测空目录无写入，且不会覆盖用户自己的同名文件。"""
        self.assertEqual(inspect_folder(self.output), FolderInspection("empty"))
        self.assertEqual(prepare_confirmed(self.output), FolderInspection("empty"))
        self.assertEqual(list(self.output.iterdir()), [])
        file = self.output / ARCHIVE_NAME
        file.write_bytes(b"unrelated")
        self.assertEqual(inspect_folder(self.output), FolderInspection("unrecognized"))
        with self.assertRaises(FileExistsError):
            prepare_confirmed(self.output)
        self.assertEqual(file.read_bytes(), b"unrelated")
        self.assertFalse((self.output / ".ai-plugin").exists())

    def test_confirmed_old_export_is_backed_up_and_merged(self):
        """同会话的重复原文、旧历史与新消息都各保留正确数量。"""
        archive = self.output / ARCHIVE_NAME
        data = _legacy_export()
        archive.write_bytes(data)
        self.assertEqual(inspect_folder(self.output), FolderInspection("legacy", 1, 3))
        self.assertEqual(archive.read_bytes(), data)
        self.assertFalse((self.output / ".ai-plugin").exists())

        self.assertEqual(prepare_confirmed(self.output), FolderInspection("current", 1, 3))
        self.assertEqual(prepare_confirmed(self.output), FolderInspection("current", 1, 3))
        state = self.output / ".ai-plugin"
        backup = state / "import-backups" / f"AI-ALL.{hashlib.sha256(data).hexdigest()}.txt"
        self.assertEqual(backup.read_bytes(), data)
        with closing(ArchiveStore(state / "archive.sqlite3")) as store:
            partial = {_KEY: Transcript([_message("重复一次"), _message("新增回复", "assistant")], "")}
            self.assertTrue(store.update(partial))
            self.assertFalse(store.update(partial))
            self.assertEqual(store.counts(), (1, 4))
            store.export(archive)
        text = archive.read_text(encoding="utf-8")
        self.assertEqual(text.count("| 重复一次"), 2)
        self.assertEqual(text.count("| 历史回复"), 1)
        self.assertEqual(text.count("| 新增回复"), 1)
        self.assertEqual(inspect_folder(self.output), FolderInspection("current", 1, 4))

    def test_import_current_portable_text_without_database(self):
        """接收从另一台设备复制过来的新版 AI-ALL.txt，包括自定义来源。"""
        archive = self.output / ARCHIVE_NAME
        temporary_db = self.output / "source.sqlite3"
        key = "inbox:sample-ai", "record-1"
        with closing(ArchiveStore(temporary_db)) as store:
            store.update({key: Transcript([_message("用一份文件交换聊天记录")], "")})
            store.export(archive)
        self.assertEqual(inspect_folder(self.output), FolderInspection("legacy", 1, 1))
        self.assertEqual(prepare_confirmed(self.output), FolderInspection("current", 1, 1))
        with closing(ArchiveStore(self.output / ".ai-plugin" / "archive.sqlite3")) as store:
            self.assertIn("用一份文件交换聊天记录", store._saved_messages("conversations", key)[0]["text"])

    def test_active_legacy_writer_is_not_replaced(self):
        """旧同步器持锁时，确认导入也不能覆盖现有归档或创建新库。"""
        existing = self.output / ARCHIVE_NAME
        data = _legacy_export()
        existing.write_bytes(data)
        with (self.output / ".sync.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            self.assertEqual(inspect_folder(self.output), FolderInspection("legacy", 1, 3))
            with self.assertRaises(LegacySyncActiveError):
                prepare_confirmed(self.output)
        self.assertEqual(existing.read_bytes(), data)
        self.assertFalse((self.output / ".ai-plugin").exists())

    def test_export_failure_preserves_original_and_can_retry(self):
        """导入库提交后写文本失败，原文件可读且重试不会再次录入相同消息。"""
        archive = self.output / ARCHIVE_NAME
        data = _legacy_export()
        archive.write_bytes(data)
        with patch.object(ArchiveStore, "export", side_effect=OSError("模拟文件占用")):
            with self.assertRaises(OSError):
                prepare_confirmed(self.output)
        self.assertEqual(archive.read_bytes(), data)
        self.assertEqual(inspect_folder(self.output), FolderInspection("legacy", 1, 3))
        self.assertEqual(prepare_confirmed(self.output), FolderInspection("current", 1, 3))


if __name__ == "__main__":
    unittest.main()
