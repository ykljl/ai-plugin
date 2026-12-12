"""test_manual_import.py 验证预览、取消、单次合并、旧记录保护和停止状态。"""

from contextlib import closing  # 标准库 contextlib 模块，测试后释放 SQLite 连接。
import json  # 标准库 json 模块，构造脱敏的最小会话和设置。
from pathlib import Path  # 标准库 pathlib 模块，限定所有样本位于项目的测试目录。
import sys  # 标准库 sys 模块，用测试替身模拟可选的 WebView 运行库。
from tempfile import TemporaryDirectory  # 标准库 tempfile 模块，自动清理本次测试的私有样本。
import unittest  # 标准库 unittest 模块，组织验证用例。
from unittest.mock import Mock, patch  # 标准库 unittest.mock 模块，隔离系统目录选择器和真实日志。

from ai_plugin.app import archive_sync_running  # 项目 app 模块，检查目录未被后台写入程序占用。
from ai_plugin.archive_setup import read_exported_messages  # 项目 archive_setup 模块，回读便携文件。
from ai_plugin.desktop import DesktopSettings, _save_settings  # 项目 desktop 模块，使用独立设置。
from ai_plugin.manual_import import ImportBatch, merge_once, preview  # 项目 manual_import 模块，单向导入。
from ai_plugin.source import Transcript  # 项目 source 模块，构造已确认的合成消息。
from ai_plugin.storage import ArchiveStore  # 项目 storage 模块，创建原归档并验证本地备份。
from ai_plugin.web_panel import PanelApi  # 项目 web_panel 模块，测试桌面窗口调用的真实 Python 方法。


class ManualImportTests(unittest.TestCase):
    """使用临时输出目录，确保测试不会修改用户的共享文件夹和登录启动设置。"""

    def setUp(self):
        """准备含一条 Codex 消息的旧归档，以及待导入的 ChatGPT 同编号会话。"""
        temp = Path(__file__).resolve().parents[1] / ".build" / "temp"
        temp.mkdir(parents=True, exist_ok=True)
        root = Path(self.enterContext(TemporaryDirectory(dir=temp)))
        self.output = root / "归档"
        self.state = self.output / ".ai-plugin"
        self.state.mkdir(parents=True)
        self.archive = self.output / "AI-ALL.txt"
        self.export = root / "导出"
        self.export.mkdir()
        self.settings = root / "settings.json"
        _save_settings(self.settings, DesktopSettings(self.output))
        (self.output / "AI-STYLE.md").write_text("请用中文回答", encoding="utf-8")
        with closing(ArchiveStore(self.state / "archive.sqlite3")) as store:
            store.update({("codex", "same"): Transcript([{"role": "user", "text": "已有内容"}], "old")})
            store.export(self.archive)
        self.initial = self.archive.read_bytes()
        chat = {"id": "same", "current_node": "node", "mapping": {"node": {
            "parent": None, "message": {"author": {"role": "user"},
                                        "content": {"content_type": "text", "parts": ["预览内容"]}},
        }}}
        self.path = self.export / "conversations.json"
        self.path.write_text(json.dumps([chat]), encoding="utf-8")
        self.enterContext(patch.dict(sys.modules, {"webview": Mock()}))
        self.api = PanelApi(self.settings)
        self.api._window = Mock()
        self.api._window.create_file_dialog.return_value = [str(self.export)]

    def test_cancel_or_expired_token_never_writes(self):
        """取消预览和复用过期凭据均不得改动文件或设置。"""
        original = self.settings.read_bytes()
        proposal = self.api.propose("chatgpt")
        self.assertIn("1 个会话", proposal["prompt"])
        self.api.cancel(proposal["token"])
        with self.assertRaises(ValueError):
            self.api.confirm(proposal["token"], True)
        self.assertEqual(self.settings.read_bytes(), original)
        self.assertEqual(self.archive.read_bytes(), self.initial)
        self.assertFalse((self.state / "import-backups").exists())

    def test_preview_imports_confirmed_bytes_and_preserves_stopped_state(self):
        """预览后源文件即使变动也只能提交已确认的内容。验证风格、旧记录、备份和状态。"""
        proposal = self.api.propose("chatgpt")
        self.path.write_text("[]", encoding="utf-8")
        with patch.object(self.api, "_start_worker") as start:
            self.api.confirm(proposal["token"], True)
            start.assert_not_called()
        with self.assertRaises(ValueError):
            self.api.confirm(proposal["token"], False)
        backup, = (self.state / "import-backups").glob("*.txt")
        self.assertEqual(backup.read_bytes(), self.initial)
        self.assertIn("请用中文回答", self.archive.read_text(encoding="utf-8"))
        self.assertCountEqual([row[-1] for row in read_exported_messages(self.output)], ["已有内容", "预览内容"])
        self.assertFalse(archive_sync_running(self.output))
        status = self.api.snapshot()
        self.assertFalse(status["login"])
        self.assertEqual(status["status"], "已停止同步")
        self.assertFalse(json.loads((self.state / "status.json").read_bytes())["watching"])

    def test_local_scope_and_partial_snapshot(self):
        """单次更新不顺带接入其他来源。缺少旧消息的部分结果也不能缩短已有会话。"""
        roots = {name: self.output.parent / name for name in ("codex", "antigravity", "gemini-cli", "claude-code")}
        with patch("ai_plugin.app.default_sources", return_value=roots), patch("ai_plugin.app._make_readers") as readers:
            readers.return_value = {}
            with self.assertRaises(ValueError):
                preview(self.output)
            self.assertEqual(set(readers.call_args.args[0]), {"codex", "antigravity"})
        batch = ImportBatch({("codex", "same"): Transcript([{"role": "assistant", "text": "新回复"}], "new")},
                            {"antigravity": 1})
        self.assertEqual(merge_once(self.output, batch), (0, 1))
        self.assertEqual(merge_once(self.output, batch), (0, 0))
        self.assertEqual([row[-1] for row in read_exported_messages(self.output)], ["已有内容", "新回复"])
        row = next(item for item in self.api.snapshot()["sources"] if item["id"] == "antigravity")
        self.assertEqual(row["pending"], 1)
