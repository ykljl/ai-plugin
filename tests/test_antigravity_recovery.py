"""test_antigravity_recovery.py 验证双日志损坏后的逐步核验、保守回退和缓存失效。"""

from contextlib import closing  # 标准库 contextlib 模块，确保临时 SQLite 数据库及时释放。
import json  # 标准库 json 模块，构造独立的 UTF-8 测试记录。
from pathlib import Path  # 标准库 pathlib 模块，组合模拟客户端目录。
import sqlite3  # 标准库 SQLite 模块，构造仅含步骤编号、类型和二进制数据的最小表。
from tempfile import TemporaryDirectory  # 标准库 tempfile 模块，自动清理临时测试目录。
import unittest  # 标准库 unittest 框架，断言恢复结果和重试状态。
from unittest.mock import patch  # 标准库 mock 模块，模拟版本切换与重解析点。
from uuid import uuid4  # 标准库 uuid 模块，生成不关联真实用户的会话编号。

from ai_plugin import antigravity_recovery as recovery  # 项目核验模块，跟踪是否执行了部分恢复。
from ai_plugin.source import SourceReader  # 项目 Antigravity 读取器，通过正式入口验证回退逻辑。


def _line(index, text, kind="USER_INPUT", **fields):
    """把合成消息转成带换行的一条日志，调用处可以按需指定额外的字段。"""
    record = {"type": kind, "step_index": index, "content": text, **fields}
    return (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")


class AntigravityRecoveryTests(unittest.TestCase):
    """全部测试数据均创建在本项目目录中，测试不触碰用户的客户端和归档。"""

    def setUp(self):
        """建立两份各有一行损坏的日志及同编号数据库。"""
        base = Path(__file__).resolve().parents[1]
        self.root = Path(self.enterContext(TemporaryDirectory(dir=base, prefix=".build-recovery-")))
        self.identifier = str(uuid4())
        folder = self.root / "brain" / self.identifier / ".system_generated" / "logs"
        folder.mkdir(parents=True)
        self.full = folder / "transcript_full.jsonl"
        self.regular = folder / "transcript.jsonl"
        self.full.write_bytes(b"\xff\n" + _line(1, "完整请求"))
        self.regular.write_bytes(b"{bad}\n" + _line(9, "仅出现在普通日志"))
        self.database = self.root / "conversations" / (self.identifier + ".db")
        self.database.parent.mkdir()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE steps(idx, step_type, step_payload)")
        self._insert((1, 14, "前缀完整请求后缀"), (9, 14, "仅出现在普通日志"))
        self.reader = SourceReader(self.root)

    def _insert(self, *rows):
        """用绑定参数写入 BLOB，二进制中可以有正文之外的字符串，不应被导出。"""
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("INSERT INTO steps VALUES (?, ?, ?)",
                           [(i, kind, text.encode("utf-8")) for i, kind, text in rows])

    def _partial(self):
        """断言部分恢复时仍列在待重试集合中，返回它的消息列表。"""
        items, missing, pending = self.reader.scan()
        self.assertEqual((missing, pending), ([], [self.identifier]))
        transcript = items[self.identifier]
        self.assertEqual(transcript.source_file, recovery.VERIFIED_PARTIAL_SOURCE)
        return transcript.messages

    def test_verify_utf8_type_order_and_user_wrapper(self):
        """用户只匹配封装中可见的请求，助手精确匹配全文，结果按可靠步骤序号排列。"""
        wrapped = "<USER_REQUEST>\n提问\n</USER_REQUEST>\n<ADDITIONAL_METADATA>隐藏字段</ADDITIONAL_METADATA>"
        self.full.write_bytes(
            _line(3, "回答", "PLANNER_RESPONSE", model="测试模型") + b"\xff\n" + _line(2, wrapped)
            + _line(4, "正文较长") + _line(5, "角色错误") + _line(6, "工具结果", "TOOL")
            + _line(7, "已截断", truncated_fields=["content"]) + _line(8, "数据库没有此步")
            + _line(True, "完整请求") + _line(10, "未换行")[:-1]
        )
        self._insert((2, 14, "提问"), (3, 15, "调试信息回答内部字段"), (4, 14, "正文"),
                     (5, 15, "角色错误"), (6, 14, "工具结果"), (7, 14, "已截断"), (10, 14, "未换行"))
        messages = self._partial()
        self.assertEqual([(m["role"], m["text"]) for m in messages], [("user", "提问"), ("assistant", "回答")])
        self.assertEqual(messages[1]["model"], "测试模型")

    def test_conflicting_and_duplicate_rows(self):
        """相同消息去重，不同消息同样能匹配时整步剔除，拒绝多行步骤和非二进制载荷。"""
        with self.full.open("ab") as file:
            file.write(_line(1, "完整请求") + _line(2, "甲") + _line(2, "乙") + _line(2, "甲"))
            file.write(_line(3, "重复步骤") + _line(4, "非二进制"))
        self._insert((2, 14, "甲乙"), (3, 14, "重复步骤"), (3, 14, "重复步骤"))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO steps VALUES (4, 14, '非二进制')")
        self.assertEqual([m["step_index"] for m in self._partial()], [1])

    def test_healthy_or_incomplete_copy_does_not_use_recovery(self):
        """还有可读日志或尾行未写完时维持原有判定，不读取数据库正文。"""
        with patch.object(recovery, "_read_verified", side_effect=AssertionError("不应恢复")):
            self.regular.write_bytes(_line(2, "健康副本"))
            self.assertEqual(self.reader.scan()[0][self.identifier].messages[0]["text"], "健康副本")
            self.regular.write_bytes(b'{"partial"')
            self.assertEqual(self.reader.scan()[0], {})
            self.regular.unlink()
            self.assertEqual(self.reader.scan()[0], {})

    def test_cached_until_logs_or_wal_change(self):
        """不变时复用已验证结果，即使主数据库未重写，也必须观察 WAL 中的新步骤版本。"""
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE steps SET step_payload=? WHERE idx=1", ("完整请求".encode(),))
            db.commit()
            self._partial()
            with patch.object(recovery, "_read_verified", side_effect=AssertionError("不能重复扫描")), \
                    patch.object(self.reader, "_read_snapshot", side_effect=AssertionError("不能重读坏日志")):
                self._partial()
            db.execute("DELETE FROM steps WHERE idx=1")
            db.commit()
            self.assertEqual(self.reader.scan()[0], {})
        self.full.write_bytes(_line(3, "重写后正常"))
        self.assertEqual(self.reader.scan()[0][self.identifier].source_file, self.full.name)

    def test_change_during_verification_and_unsafe_files(self):
        """在核验期间另一份日志发生变化、遇到重解析点或数据库损坏时均不发布。"""
        verify = recovery._read_verified

        def changed(*args):
            """在两次版本检查之间更新普通日志，模拟并发写入。"""
            result = verify(*args)
            with self.regular.open("ab") as handle:
                handle.write(_line(10, "新增"))
            return result

        with patch.object(recovery, "_read_verified", side_effect=changed):
            self.assertEqual(self.reader.scan()[0], {})
        with patch.object(recovery, "_is_reparse_point", return_value=True):
            self.assertEqual(self.reader.scan()[0], {})
        self.database.write_bytes(b"invalid sqlite")
        self.assertEqual(self.reader.scan()[0], {})
