"""用合成聊天验证程序入口、持续同步和受保护的用户文件。"""

from concurrent.futures import ThreadPoolExecutor  # 标准库线程执行器，在测试中运行真实同步循环。
import json  # 标准库 JSON 模块，构造各连接器读取的样本日志。
from pathlib import Path  # 标准库路径类型，用于所有测试输入和输出。
from tempfile import TemporaryDirectory  # 标准库临时目录工厂，自动清理项目内样本。
from threading import Event  # 标准库线程事件，安全停止后台循环。
import time  # 标准库时间模块，用于截止时间和轮询。
import unittest  # 标准库测试框架，验证输出和错误路径。
from uuid import uuid4  # 标准库 UUID 生成函数，给每个合成会话合法编号。

from ai_plugin.app import archive_sync_running, run  # 项目运行入口，测试实际使用的持续同步流程。


from ai_plugin.conversation_browser import ConversationBrowser  # 项目浏览层，用于验证归档后的元数据。
from ai_plugin.source_inventory import observed_sources, sync_state  # 项目状态读取与显示规则。


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATE = "2026-01-01T08:00:00Z"


def append_json(path: Path, record: dict) -> None:
    """给合成 JSONL 追加一条完整记录，模拟真实客户端落盘。"""
    with path.open("ab") as stream:
        stream.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))


class SyncTests(unittest.TestCase):
    """验证多个来源写入一份归档，以及重新打开已归档文件夹。"""

    def test_live_two_clients_and_generic_producer(self):
        """Codex、Antigravity 和其他 AI 入口使用同一编号也应各自同步。"""
        with TemporaryDirectory(prefix=".build-test-", dir=PROJECT_ROOT) as folder:
            root = Path(folder)
            output = root / "聊天归档"
            codex = root / "codex"
            antigravity = root / "antigravity"
            identifier = str(uuid4())
            codex_log = codex / "sessions" / f"rollout-2026-01-01T08-00-00-{identifier}.jsonl"
            ag_log = antigravity / "brain" / identifier / ".system_generated" / "logs" / "transcript_full.jsonl"
            codex_log.parent.mkdir(parents=True)
            ag_log.parent.mkdir(parents=True)

            # Codex 使用会话头和已经呈现给用户的 item_completed 项。
            append_json(codex_log, {"type": "session_meta", "payload": {"id": identifier, "source": "vscode", "cwd": str(root / "demo-project")}})
            append_json(codex_log, {
                "type": "event_msg", "timestamp": DATE,
                "payload": {"type": "item_completed", "item": {
                    "type": "UserMessage", "id": "sample-user", "content": [{"type": "text", "text": "Codex 原始消息"}],
                }},
            })
            append_json(ag_log, {
                "type": "USER_INPUT", "content": "Antigravity 原始消息", "step_index": 0, "created_at": DATE,
            })

            stop = Event()
            archive = output / "AI-ALL.txt"
            roots = {"codex": codex, "antigravity": antigravity}
            with ThreadPoolExecutor(max_workers=1) as pool:
                worker = pool.submit(run, output, sources=roots, stop_requested=stop.is_set)
                try:
                    self.wait_for_text(archive, ("Codex 原始消息", "Antigravity 原始消息"), worker)
                    append_json(codex_log, {"type": "turn_context", "payload": {"model": "codex-test"}})
                    append_json(codex_log, {
                        "type": "event_msg", "timestamp": DATE,
                        "payload": {"type": "item_completed", "item": {
                            "type": "AgentMessage", "id": "sample-assistant", "phase": "final_answer",
                            "content": [{"type": "Text", "text": "Codex 新增回复"}],
                        }},
                    })
                    append_json(ag_log, {
                        "type": "PLANNER_RESPONSE", "content": "Antigravity 新增回复", "step_index": 1,
                        "created_at": DATE, "model": "antigravity-test",
                    })
                    inbox = output / ".ai-plugin" / "inbox"
                    (inbox / "test.json").write_text(json.dumps({
                        "schema_version": 1, "source": "external-ai", "conversation_id": identifier,
                        "messages": [{"role": "user", "text": "外部连接器消息"}],
                    }, ensure_ascii=False), encoding="utf-8")
                    contents = self.wait_for_text(
                        archive, ("Codex 新增回复", "Antigravity 新增回复", "外部连接器消息"), worker
                    )
                    self.assertIn("归档结束 · 3 个会话，5 条文本消息", contents)
                    self.assertEqual(contents.count("Codex 原始消息"), 1)
                    # 单独调整风格时无需等新聊天，后台应更新同一份可携带的备份。
                    (output / "AI-STYLE.md").write_text("简洁、先给结论", encoding="utf-8")
                    styled = self.wait_for_text(archive, ("简洁、先给结论", "Codex 新增回复"), worker)
                    self.assertLess(styled.index("简洁、先给结论"), styled.index("聊天正文"))
                    # 查看平台索引和后台状态。项目及模型来自实际日志字段。
                    session, = ConversationBrowser(output, "codex").sessions()
                    self.assertEqual((session.title, session.count, session.models), ("Codex 原始消息", 2, ("codex-test",)))
                    self.assertEqual(session.project, str(root / "demo-project"))
                    ag_session, = ConversationBrowser(output, "antigravity").sessions()
                    self.assertEqual((ag_session.project, ag_session.models), ("", ("antigravity-test",)))
                    self.assertTrue(archive_sync_running(output))
                    self.assertIn("chatgpt", observed_sources(output))
                    self.assertEqual(sync_state(True, True), "实时同步中")
                finally:
                    stop.set()
                self.assertEqual(worker.result(timeout=5), 0)

            self.assertFalse(archive_sync_running(output))
            self.assertEqual(sync_state(False, True), "已停止同步")
            self.assertEqual(sync_state(False, False), "未同步")
            # 关闭两个原始来源后，数据库保存的会话仍能从同一个目录恢复。
            self.assertEqual(run(output, once=True, sources={}), 0)
            self.assertIn("Codex 新增回复", archive.read_text(encoding="utf-8"))

    def test_does_not_replace_unrelated_text_file(self):
        """目录已有用户自己的同名文件时，程序给出错误并保护原文件。"""
        with TemporaryDirectory(prefix=".build-test-", dir=PROJECT_ROOT) as folder:
            root = Path(folder)
            archive = root / "AI-ALL.txt"
            archive.write_text("用户文件样本", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                run(root, once=True, sources={})
            self.assertEqual(archive.read_text(encoding="utf-8"), "用户文件样本")
            self.assertFalse((root / ".ai-plugin").exists())

    def wait_for_text(self, archive, expected, worker):
        """等待整份合并稿包含预期文本。后台异常发生时立即让测试失败。"""
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if worker.done():
                self.fail(f"后台进程提前退出 {worker.result()}")
            try:
                contents = archive.read_text(encoding="utf-8")
            except OSError:
                time.sleep(0.05)
                continue
            if all(text in contents for text in expected):
                return contents
            time.sleep(0.05)
        self.fail("合并档案未在期限内更新。")
