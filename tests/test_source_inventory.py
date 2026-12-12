"""用合成账号验证来源统计、旧版归档和账号本机保存。"""

import json  # 标准库 JSON 模块，用于构造外部连接器的输入快照。
from pathlib import Path  # 标准库路径类型，定位 D 盘项目内的临时测试文件夹。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，测试结束时清理虚拟聊天。
import unittest  # 标准库单元测试框架，报告来源账号的回归结果。

from ai_plugin.conversation_browser import ConversationBrowser  # 项目本地会话浏览器，验证旧数据仍可打开。
from ai_plugin.app import run  # 项目归档入口，通过一次扫描验证接入到归档的完整链路。
from ai_plugin.source import Transcript  # 项目会话数据结构，用于验证 SQLite 更新和旧文本导出。
from ai_plugin.source_inventory import SourceInventory, set_manual_names  # 项目来源读取与账号标注接口。
from ai_plugin.storage import ArchiveStore  # 项目存储接口，用来创建合成会话数据库。


class SourceInventoryTests(unittest.TestCase):
    """测试来源和账号统计，所有样本只包含虚拟平台账号。"""

    def setUp(self) -> None:
        """在 D 盘项目内为每个测试创建隔离的共享文件夹。"""
        temporary = TemporaryDirectory(prefix=".build-inventory-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.state = self.output / ".ai-plugin"
        self.state.mkdir()
        self.inventory = SourceInventory()

    def _publish(self, identifier: str, account: str) -> Path:
        """模拟连接器写入带账号的会话，返回快照路径方便测试后续修改。"""
        folder = self.state / "inbox"
        folder.mkdir(exist_ok=True)
        path = folder / f"{identifier}.json"
        path.write_text(
            json.dumps({
                "schema_version": 1, "source": "sample-ai", "conversation_id": identifier,
                "account": account, "messages": [{"role": "user", "text": "合成聊天正文"}],
            }),
            encoding="utf-8",
        )
        return path

    def test_connector_accounts_follow_real_archive_and_stay_out_of_portable_text(self) -> None:
        """验证第三方写入后才出现平台，同平台的两个账号各有独立会话统计。"""
        self.assertEqual(self.inventory.read(self.output), ())
        self._publish("one", "账号甲")
        self._publish("two", "账号乙")
        self._publish("three", "账号甲")
        self._publish("bad", "账号\n无效")
        # 无效账号快照进入待处理列表，其余有效会话仍正常归档。
        self.assertEqual(run(self.output, once=True, sources={}), 1)
        platform, = self.inventory.read(self.output)
        self.assertEqual(platform.platform, "sample-ai")
        self.assertEqual(dict(platform.accounts), {"账号甲": 2, "账号乙": 1})
        set_manual_names(self.output, platform.source, "个人工作，个人学习，个人工作")
        updated, = self.inventory.read(self.output)
        self.assertEqual(updated.manual_names, ("个人工作", "个人学习"))
        self.assertEqual(updated.accounts, platform.accounts)
        text = (self.output / "AI-ALL.txt").read_text(encoding="utf-8")
        for label in ("账号甲", "账号乙", "个人工作", "个人学习"):
            self.assertNotIn(label, text)
        set_manual_names(self.output, platform.source, "")
        cleared, = self.inventory.read(self.output)
        self.assertFalse(cleared.manual_names)

    def test_legacy_database_and_portable_archive_show_source_with_unknown_account(self) -> None:
        """兼容缺少账号表的旧数据库与从其他电脑复制来的单文件归档。"""
        db_path = self.state / "archive.sqlite3"
        store = ArchiveStore(db_path)
        try:
            store.update({("codex", "older"): Transcript([{"role": "user", "text": "旧会话"}], "sample")})
            store.export(self.output / "AI-ALL.txt")
            # 模拟 v0.7.0 会话库：正文存在，浏览元数据表尚未创建。
            store.connection.execute("DROP TABLE conversation_accounts")
            store.connection.execute("DROP TABLE conversation_details")
            store.connection.commit()
        finally:
            store.close()
        platform, = self.inventory.read(self.output)
        browser = ConversationBrowser(self.output, "codex")
        self.assertEqual(browser.messages("older")[0]["text"], "旧会话")
        self.assertEqual(browser.sessions()[0].title, "旧会话")
        self.assertEqual((platform.platform, platform.accounts), ("ChatGPT / Codex", (("", 1),)))
        set_manual_names(self.output, "codex", "常用账号")
        db_path.unlink()
        portable, = self.inventory.read(self.output)
        self.assertEqual(browser.sessions()[0].count, 1)
        self.assertEqual(browser.messages("older")[0]["text"], "旧会话")
        self.assertEqual(portable.accounts, (("", 1),))
        self.assertEqual(portable.manual_names, ("常用账号",))

    def test_conflicting_connector_labels_do_not_assign_existing_session(self) -> None:
        """连接器对同一会话反复给出相异标签时，账号归属降为未知。"""
        self._publish("one", "账号甲")
        run(self.output, once=True, sources={})
        self._publish("one", "账号乙")
        run(self.output, once=True, sources={})
        self._publish("one", "账号甲")
        run(self.output, once=True, sources={})
        platform, = self.inventory.read(self.output)
        self.assertEqual(platform.accounts, (("", 1),))
