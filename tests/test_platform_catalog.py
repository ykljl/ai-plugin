"""验证平台合并、零聊天项目和中文标题恢复。"""

from contextlib import closing  # 标准库上下文工具，让测试数据库及时关闭。
from pathlib import Path  # 标准库路径类型，在项目所在磁盘创建合成归档。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，自动清理合成内容。
from unittest.mock import patch  # 标准库 unittest.mock 模块，用隔离目录代替本机真实项目库。
import unittest  # 标准库单元测试框架。

from ai_plugin.conversation_browser import ConversationBrowser  # 项目只读会话浏览器。
from ai_plugin.project_catalog import projects_for_platform, save_chatgpt_projects  # 项目清单读写入口。
from ai_plugin.source import Transcript, conversation_title  # 项目标准会话与标题整理工具。
from ai_plugin.source_inventory import SourceInventory  # 项目来源统计。
from ai_plugin.storage import ArchiveStore  # 项目归档写入入口。


class PlatformCatalogTests(unittest.TestCase):
    """确保合并入口后仍可区分同编号会话。"""

    def test_aggregate_sources_and_preserve_chatgpt_projects_without_sessions(self):
        """聚合 Antigravity 入口、区分 ChatGPT 与 Codex，并显示未导入聊天的项目。"""
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1], prefix=".build-platforms-") as temp:
            output = Path(temp)
            state = output / ".ai-plugin"
            state.mkdir()
            with closing(ArchiveStore(state / "archive.sqlite3")) as store:
                store.update({
                    (source, "same-id"): Transcript([{"role": "user", "text": content}], "fixture")
                    for source, content in (
                        ("antigravity", "桌面端中文"), ("antigravity-ide", "编辑器中文"),
                        ("antigravity-cli", "命令行中文"), ("codex", "独立的 Codex 会话"),
                        ("inbox:chatgpt", "独立的 ChatGPT 会话"),
                    )
                })
                # 模拟上一版已经建索引但 title 仍是空字符串的记录。
                with store.connection:
                    store.connection.execute("UPDATE conversation_details SET title = '' WHERE source = 'antigravity'")
            save_chatgpt_projects(output, [{"id": "g-p-fixture", "name": "暂无会话的项目"}])
            with patch("ai_plugin.app.default_sources", return_value={"codex": output / "test-codex"}):
                self.assertEqual(projects_for_platform(output, "chatgpt")[0].name, "暂无会话的项目")
            rows = {row.source: sum(count for _, count in row.accounts)
                    for row in SourceInventory().read(output, include_unaggregated=True)}
            self.assertEqual((rows["antigravity"], rows["chatgpt"]), (3, 2))
            self.assertNotIn("codex", rows)
            self.assertNotIn("antigravity-cli", rows)
            self.assertNotIn("antigravity-ide", rows)
            browser = ConversationBrowser(output, "antigravity")
            sessions = browser.sessions()
            self.assertEqual({session.title for session in sessions}, {"桌面端中文", "编辑器中文", "命令行中文"})
            for session in sessions:
                self.assertEqual(browser.messages(session.identifier, session.source)[0]["text"], session.title)
            self.assertFalse(browser.messages("same-id", "codex"))

    def test_recover_only_valid_chinese_mojibake(self):
        """原生中文、拉丁语和可逆 UTF-8 乱码在展示端得到正确结果。"""
        original = "中文会话标题"
        self.assertEqual(conversation_title(original), original)
        self.assertEqual(conversation_title(original.encode("utf-8").decode("latin-1")), original)
        self.assertEqual(conversation_title("Résumé"), "Résumé")
        # 中文按 GBK 误读后可能仍是汉字，不能仅靠“存在汉字”判断编码无误。
        for title in ("你好", "测试", "聊天", "会话", "项目"):
            self.assertEqual(conversation_title(title.encode("utf-8").decode("gbk")), title)
        for original in ("项目开发 · UTF-8", "会话😀", "Résumé 中文", "文件�", "???"):
            self.assertEqual(conversation_title(original), original)
