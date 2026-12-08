"""使用合成会话，验证通用接入口的校验、增量读取与去重行为。"""

import json  # 标准库模块，将测试会话转换为标准接入 JSON。
import os  # 标准库模块，设置精确的修改时间以测试多个文件的选取顺序。
import tempfile  # 标准库模块，在 D 盘项目下创建并自动清理临时样本目录。
import unittest  # 标准库单元测试框架，运行通用接入口的回归测试。
from pathlib import Path  # 标准库类型，定位项目、接入目录和测试文件。
from unittest.mock import patch  # 标准库测试工具，用小样本覆盖大小和文件属性边界。

from ai_plugin import inbox  # 本项目的通用输入模块，包含文件扫描和快照转换逻辑。


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class InboxTests(unittest.TestCase):
    """测试接入协议，所有文件都是项目目录内的虚拟聊天。"""

    def setUp(self) -> None:
        """创建测试专用目录和读入器，保证每个测试拥有独立的缓存。"""
        temp = tempfile.TemporaryDirectory(prefix="inbox-fixture-", dir=PROJECT_ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.reader = inbox.InboxReader(self.root)

    def write_snapshot(self, name: str, text: str, *, source: str = "sample-ai") -> Path:
        """写入一条合成用户消息，并返回生成的文件路径。"""
        path = self.root / name
        payload = {
            "schema_version": 1,
            "source": source,
            "conversation_id": "conversation_1",
            "messages": [{"role": "user", "text": text, "created_at": "2026-12-08T09:30:00+08:00"}],
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_scan_reads_multiple_sources_and_reuses_cached_snapshot(self) -> None:
        """两个来源的同编号不冲突，文件未变时重复扫描可重用已验证的记录。"""
        self.write_snapshot("alpha.json", "虚拟用户文本")
        self.write_snapshot("beta.JSON", "Another AI", source="other-ai")
        first, pending = self.reader.scan()
        self.assertFalse(pending)
        self.assertEqual(set(first), {("sample-ai", "conversation_1"), ("other-ai", "conversation_1")})
        message = first["sample-ai", "conversation_1"].messages[0]
        self.assertEqual(message["text"], "虚拟用户文本")
        self.assertEqual(message["created_at"], "2026-12-08T09:30:00+08:00")
        self.assertIsNone(message["step_index"])
        next_scan, pending = self.reader.scan()
        self.assertFalse(pending)
        self.assertIs(next_scan["sample-ai", "conversation_1"], first["sample-ai", "conversation_1"])

    def test_latest_duplicate_wins_and_removed_file_does_not_replay_older_input(self) -> None:
        """验证同一会话的多个快照按时间、文件名排序，删除新快照后不回退。"""
        old = self.write_snapshot("a.json", "old")
        winner = self.write_snapshot("z.json", "deterministic")
        stamp = 1_800_000_000_000_000_000
        os.utime(old, ns=(stamp, stamp))
        os.utime(winner, ns=(stamp, stamp))

        key = ("sample-ai", "conversation_1")
        snapshots, pending = self.reader.scan()
        self.assertFalse(pending)
        self.assertEqual(snapshots[key].messages[0]["text"], "deterministic")

        # 后写入的文件拥有更新的时间，优先级高于文件名。
        self.write_snapshot("a.json", "new content")
        stamp += 1_000_000_000
        os.utime(old, ns=(stamp, stamp))
        snapshots, pending = self.reader.scan()
        self.assertFalse(pending)
        self.assertEqual(snapshots[key].messages[0]["text"], "new content")
        old.unlink()
        snapshots, pending = self.reader.scan()
        self.assertFalse(pending)
        self.assertNotIn(key, snapshots)

    def test_partial_or_unsafe_input_reports_filenames_without_content(self) -> None:
        """坏快照只报文件名。写入完成后，同一文件可在下一轮进入归档。"""
        partial = self.root / "partial.json"
        partial.write_text('{"messages":["do not echo this text"', encoding="utf-8")
        self.write_snapshot("invalid-source.json", "text", source="../private")
        self.write_snapshot("isolated-surrogate.json", "\ud800")

        snapshots, pending = self.reader.scan()
        self.assertFalse(snapshots)
        self.assertEqual(pending, ["invalid-source.json", "isolated-surrogate.json", "partial.json"])

        self.write_snapshot("partial.json", "now complete")
        snapshots, pending = self.reader.scan()
        self.assertEqual(pending, ["invalid-source.json", "isolated-surrogate.json"])
        self.assertEqual(snapshots["sample-ai", "conversation_1"].messages[0]["text"], "now complete")

    def test_size_limit_prevents_opening_large_snapshot(self) -> None:
        """用临时调低的读取上限验证超限文件会在解析前被拒绝。"""
        self.write_snapshot("oversized.json", "x" * 300)
        with patch.object(inbox, "_MAX_SNAPSHOT_BYTES", 256):
            snapshots, pending = self.reader.scan()
        self.assertFalse(snapshots)
        self.assertEqual(pending, ["oversized.json"])

    def test_reparse_point_is_refused_before_opening(self) -> None:
        """不依赖 Windows 管理员权限，验证重解析标志会阻止文件读取。"""
        self.write_snapshot("redirect.json", "contained")
        # 两次目录检查之间，把候选文件模拟成重解析点。
        with patch.object(inbox, "_is_reparse_point", side_effect=[False, True, False]):
            snapshots, pending = self.reader.scan()
        self.assertFalse(snapshots)
        self.assertEqual(pending, ["redirect.json"])


if __name__ == "__main__":
    unittest.main()
