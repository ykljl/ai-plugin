"""tests/test_chatgpt_export.py 用合成数据验证 ChatGPT 导出、来源隔离和单文件恢复。"""

from datetime import UTC, datetime, timedelta  # 标准库时间工具，核对 Unix 秒数及 UTC 时区。
import json  # 标准库 JSON 模块，构造原生导出和 Codex 日志。
from pathlib import Path  # 标准库路径类型，限定测试数据所在的目录。
from tempfile import TemporaryDirectory  # 标准库临时目录管理器，测试结束后清理样本。
import unittest  # 标准库单元测试框架，组织成功和失败路径。
from uuid import uuid4  # 标准库 UUID 生成器，为每份合成会话分配独立编号。

from ai_plugin.app import run  # 项目同步入口，验证实际归档流程。
from ai_plugin.chatgpt_export import read_export  # 项目 ChatGPT 读取器，解析单文件或连续分片。
from ai_plugin.conversation_browser import ConversationBrowser  # 项目浏览层，验证数据库和便携副本。


TEMP_ROOT = Path(__file__).resolve().parents[1] / ".build" / "temp"
CREATED = 1_767_225_600


def _node(parent: str, role: str, text: str, kind: str = "text", **fields) -> dict:
    """按照给定的父节点、角色和内容构造消息，允许单独覆盖接收人等字段。"""
    return {
        "parent": parent,
        "message": {
            "author": {"role": role},
            "content": {"content_type": kind, "parts": [text]},
            "create_time": CREATED,
            "recipient": "all",
            "metadata": {},
            **fields,
        },
    }


def _conversation() -> dict:
    """返回一次独立的中文问答，根节点没有消息，默认选中完整问答分支。"""
    return {
        "conversation_id": str(uuid4()),
        "title": "中文会话标题",
        "default_model_slug": "default-test",
        "current_node": "answer",
        "mapping": {
            "root": {"parent": None, "message": None},
            "question": _node("root", "user", "请举个例子"),
            "answer": _node("question", "assistant", "这是中文示例", create_time=CREATED + 1),
        },
    }


def _write(root: Path, *conversations: dict, name: str = "conversations.json") -> None:
    """用 UTF-8 保存一组会话，指定 name 可在同一目录构造多个分片。"""
    (root / name).write_text(json.dumps(conversations, ensure_ascii=False), encoding="utf-8")


class ChatGPTExportTests(unittest.TestCase):
    """使用隔离的临时目录验证各类原生导出，不依赖本机账号及真实聊天。"""

    def setUp(self):
        """为每项测试分别建立输入目录和归档位置，防止不同用例相互影响。"""
        TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=TEMP_ROOT)))
        self.export = self.root / "原生导出"
        self.export.mkdir()
        self.output = self.root / "共享目录"

    def test_current_branch_and_visible_text_only(self):
        """沿 parent 恢复当前分支的可见文本，过滤附件对象、内部消息和其他回答。"""
        chat = _conversation()
        nodes = chat["mapping"]
        nodes["question"]["message"]["content"] = {
            "content_type": "multimodal_text",
            "parts": ["看看这张图", {"asset_pointer": "忽略附件地址"}, "请举个例子"],
        }
        # 刻意让字典插入顺序与真实父子链不同，避免按文件中的排列错误归档。
        nodes["other"] = _node("question", "assistant", "另一个分支")
        nodes["system"] = _node("question", "system", "系统消息")
        nodes["tool"] = _node("system", "tool", "工具结果")
        nodes["hidden"] = _node("tool", "user", "隐藏消息", metadata={"is_visually_hidden_from_conversation": True})
        nodes["call"] = _node("hidden", "assistant", "工具请求", recipient="python")
        nodes["thought"] = _node("call", "assistant", "内部内容", "thoughts")
        nodes["recap"] = _node("thought", "assistant", "内部摘要", "reasoning_recap")
        nodes["answer"]["parent"] = "recap"
        nodes["answer"]["message"]["metadata"] = {"model_slug": "actual-test"}
        _write(self.export, chat)

        transcript = read_export(self.export)[chat["conversation_id"]]
        self.assertEqual(transcript.title, "中文会话标题")
        question, answer = transcript.messages
        self.assertEqual((question["role"], answer["role"]), ("user", "assistant"))
        self.assertEqual("".join(question["text"].split()), "看看这张图请举个例子")
        self.assertEqual((answer["text"], answer["model"]), ("这是中文示例", "actual-test"))
        # 同时接受 Z 和 +00:00 两种 ISO 写法，时间必须对应相同的 UTC 秒。
        created = datetime.fromisoformat(answer["created_at"])
        self.assertEqual(created.utcoffset(), timedelta(0))
        self.assertEqual(created, datetime.fromtimestamp(CREATED + 1, UTC))

    def test_numbered_parts_id_fallback_and_textless_chat(self):
        """跨分片保留两种编号格式和默认模型，纯附件会话不计为可阅读的聊天。"""
        first, second, image = _conversation(), _conversation(), _conversation()
        second["id"] = second.pop("conversation_id")
        image["current_node"] = "question"
        image["mapping"]["question"]["message"]["content"] = {
            "content_type": "multimodal_text", "parts": [{"asset_pointer": "只有附件"}],
        }
        _write(self.export, first, image, name="conversations-000.json")
        _write(self.export, second, name="conversations-001.json")
        result = read_export(self.export)
        self.assertEqual(set(result), {first["conversation_id"], second["id"]})
        self.assertEqual(result[second["id"]].messages[-1]["model"], "default-test")

    def test_stable_project_keys(self):
        """三种项目字段都可定位同一项目，普通自定义 GPT 编号不能冒充项目。"""
        for field in ("conversation_template_id", "project_id", "gizmo_id"):
            with self.subTest(field=field):
                chat = _conversation()
                chat[field] = "g-p-demo"
                _write(self.export, chat)
                self.assertEqual(read_export(self.export)[chat["conversation_id"]].project, "@chatgpt/g-p-demo")
        chat["gizmo_id"] = "g-ordinary"
        _write(self.export, chat)
        self.assertEqual(read_export(self.export)[chat["conversation_id"]].project, "")

    def test_reject_empty_mixed_gapped_or_duplicate_exports(self):
        """缺少分片、导出混放或会话编号冲突时拒绝整批输入，避免静默丢失。"""
        first, second = _conversation(), _conversation()
        cases = {
            "空目录": {},
            "混放": {"conversations.json": first, "conversations-000.json": second},
            "缺首片": {"conversations-001.json": first},
            "缺中片": {"conversations-000.json": first, "conversations-002.json": second},
            "跨片重复": {"conversations-000.json": first, "conversations-001.json": first},
        }
        for label, files in cases.items():
            with self.subTest(label=label):
                folder = self.export / label
                folder.mkdir()
                for name, chat in files.items():
                    _write(folder, chat, name=name)
                with self.assertRaises(ValueError):
                    read_export(folder)
        _write(self.export, first, first)
        with self.assertRaises(ValueError):
            read_export(self.export)

    def test_reject_broken_branch_and_invalid_json(self):
        """环、父节点缺失和损坏的分片都应报错，不能只返回已经读完的前半部分。"""
        _write(self.export, _conversation(), name="conversations-000.json")
        for parent in ("answer", "missing"):
            with self.subTest(parent=parent):
                broken = _conversation()
                broken["mapping"]["question"]["parent"] = parent
                _write(self.export, broken, name="conversations-001.json")
                with self.assertRaises(ValueError):
                    read_export(self.export)
        (self.export / "conversations-001.json").write_text("[{", encoding="utf-8")
        with self.assertRaises(ValueError):
            read_export(self.export)

    def test_reimport_preserves_history_and_same_id_codex_in_portable_copy(self):
        """重复导入和较旧的导出不能缩短历史，同编号的 Codex 会话也应单独保留。"""
        chat = _conversation()
        identifier = chat["conversation_id"]
        chat["project_id"] = "g-p-demo"
        _write(self.export, chat)
        # 同一份导出执行两次，模拟用户重复点击导入。
        for _ in range(2):
            self.assertEqual(run(self.output, once=True, sources={"chatgpt": self.export}), 0)
        session, = ConversationBrowser(self.output, "chatgpt").sessions()
        self.assertEqual((session.source, session.identifier, session.count), ("chatgpt", identifier, 2))
        self.assertEqual((session.project, session.title), ("@chatgpt/g-p-demo", "中文会话标题"))

        # 旧版本只有用户问题，回复仍应从本地归档恢复。
        chat["current_node"] = "question"
        del chat["mapping"]["answer"]
        _write(self.export, chat)
        codex = self.root / "codex"
        log = codex / "sessions" / f"rollout-2026-01-01T08-00-00-{identifier}.jsonl"
        log.parent.mkdir(parents=True)
        rows = [
            {"type": "session_meta", "payload": {"id": identifier, "source": "vscode"}},
            {"type": "event_msg", "timestamp": "2026-01-01T08:00:00Z", "payload": {
                "type": "item_completed", "item": {
                    "type": "UserMessage", "id": "sample", "content": [{"type": "text", "text": "Codex 问题"}],
                },
            }},
        ]
        log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        self.assertEqual(run(self.output, once=True, sources={"chatgpt": self.export, "codex": codex}), 0)

        # 仅复制文本，确保下面的验证无法意外读取原有 SQLite 数据库。
        portable = self.root / "单文件副本"
        portable.mkdir()
        (portable / "AI-ALL.txt").write_bytes((self.output / "AI-ALL.txt").read_bytes())
        for folder in (self.output, portable):
            with self.subTest(folder=folder.name):
                browser = ConversationBrowser(folder, "chatgpt")
                counts = [(row.source, row.count) for row in browser.sessions()]
                self.assertCountEqual(counts, [("chatgpt", 2), ("codex", 1)])
                chat_messages = browser.messages(identifier, "chatgpt")
                codex_messages = browser.messages(identifier, "codex")
                self.assertEqual([row["text"] for row in chat_messages], ["请举个例子", "这是中文示例"])
                self.assertEqual([row["text"] for row in codex_messages], ["Codex 问题"])
