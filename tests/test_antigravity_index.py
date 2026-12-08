"""验证把旧版 Antigravity 模型与工作区补录到已有归档，无需再次导入聊天。"""

from contextlib import closing  # 标准库资源管理工具，在断言后关闭 SQLite 连接。
import json  # 标准库 JSON 模块，用于构造合成日志与摘要。
from pathlib import Path  # 标准库路径类型，用项目盘下的测试目录保存样本。
import sqlite3  # 标准库数据库模块，生成合成 Antigravity 摘要。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，退出测试时清理样本。
import unittest  # 标准库单元测试框架。

from ai_plugin.app import refresh_archive_index, run  # 项目补录和常规同步入口。
from ai_plugin.conversation_browser import ConversationBrowser  # 项目会话索引读取器。
from ai_plugin.storage import ArchiveStore  # 项目归档数据库，准备仅有正文的旧记录。


class AntigravityIndexTests(unittest.TestCase):
    """使用虚拟会话验证模型工具步骤、原始标题和已有正文。"""

    def test_summary_and_model_backfill_preserves_existing_archive(self):
        """只补录已归档编号，即使原日志变化也不替换旧正文或便携文件。"""
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1], prefix=".build-ag-index-") as temp:
            directory = Path(temp)
            root = directory / "antigravity"
            output = directory / "output"
            identifier = "ea01b35c-960e-444a-98bf-0872dbea5396"
            source = root / "brain" / identifier / ".system_generated" / "logs"
            source.mkdir(parents=True)
            transcript = source / "transcript_full.jsonl"
            original = {"type":"USER_INPUT", "content":"原会话正文", "step_index": 0}
            transcript.write_text(json.dumps(original) + "\n", encoding="utf-8")
            self.assertEqual(run(output, once=True, sources={"antigravity": root}), 0)
            archive = output / "AI-ALL.txt"
            before = archive.read_bytes()
            restored = ConversationBrowser(output, "antigravity")
            self.assertEqual(restored.sessions()[0].project, "")
            with closing(sqlite3.connect(root / "conversation_summaries.db")) as db, db:
                db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT, title TEXT)")
                db.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                           (identifier, '["file:///d%3A/example/Workspace%20Notes"]', "项目原标题"))
            log = [
                {**original, "content":"后来修改的正文"},
                {"type":"PLANNER_RESPONSE", "content":"", "model":"example-tool-model", "step_index": 1},
            ]
            transcript.write_text("".join(json.dumps(event) + "\n" for event in log), encoding="utf-8")
            self.assertEqual(refresh_archive_index(output, {"antigravity": root}), 1)
            session, = restored.sessions()
            self.assertEqual((session.project, session.models, session.title),
                             ("D:\\example\\Workspace Notes", ("example-tool-model",), "项目原标题"))
            self.assertEqual(restored.messages(identifier)[0]["text"], "原会话正文")
            self.assertEqual(archive.read_bytes(), before)
            self.assertEqual(refresh_archive_index(output, {"antigravity": root}), 0)
