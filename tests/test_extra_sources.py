"""用合成日志检验 Claude Code 和 Gemini CLI 本机记录适配器。"""

import json  # Python 标准库 JSON 模块，用于序列化测试记录。
from pathlib import Path  # Python 标准库路径类型，用于在项目内创建临时测试目录。
from tempfile import TemporaryDirectory  # Python 标准库工具，测试结束自动清理合成日志。
import unittest  # Python 标准库测试框架，无需安装测试依赖。

from ai_plugin.extra_sources import ClaudeReader, GeminiReader  # 项目中的待测客户端适配器。


_SESSION = "8fb38cb7-f85a-4e9c-b733-7a17c93cf089"
_OTHER = "bc7f5171-4bbf-4e96-a22a-7bb1a536e7b2"
_TIME = "2026-12-08T02:03:04.000Z"


def _line(row: dict) -> bytes:
    """将一条 JSONL 记录转换为实际磁盘使用的 UTF-8 字节。"""
    return (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")


def _claude_row(role: str, content: str | list, index: int, **flags: object) -> dict:
    """构造一条主会话事件，并允许测试覆盖元数据标志。"""
    return {
        "type": role,
        "uuid": f"d20101d4-a939-486f-807a-0000000000{index:02d}",
        "sessionId": _SESSION,
        "timestamp": _TIME,
        "message": {"role": role, "content": content},
        **flags,
    }


def _gemini_row(identifier: str, kind: str, content: str | list, **fields: object) -> dict:
    """构造一条 Gemini 消息，额外属性用于模拟显示内容或工具数据。"""
    return {"id": identifier, "type": kind, "timestamp": _TIME, "content": content, **fields}


class ExtraSourcesTests(unittest.TestCase):
    """在 D 盘项目内测试两种来源，不读取当前用户的真实聊天。"""

    def setUp(self) -> None:
        """为每项测试创建独立的 Unicode 路径，并注册自动清理。"""
        temporary = TemporaryDirectory(prefix="适配器测试-", dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_claude_filters_metadata_deduplicates_and_retries_half_line(self) -> None:
        """夹入隐藏内容并分两次追加回复，确认只更新完整可见的消息。"""
        project = self.root / "projects" / "D--projects-test"
        project.mkdir(parents=True)
        path = project / f"{_SESSION}.jsonl"
        user = _claude_row("user", "你好，Claude", 1)
        assistant = _claude_row("assistant", [
            {"type": "thinking", "thinking": "内部思考"},
            {"type": "text", "text": "已收到"},
            {"type": "tool_use", "input": {"command": "内部操作"}},
        ], 2)
        path.write_bytes(b"".join(_line(row) for row in (
            user, assistant, assistant,
            _claude_row("user", "上下文摘要", 3, isCompactSummary=True),
            _claude_row("assistant", "子代理回复", 4, isSidechain=True),
            _claude_row("user", "<local-command-stdout>客户端输出</local-command-stdout>", 5),
            _claude_row("user", [{"type": "tool_result", "content": "工具结果"}], 6),
            _claude_row("user", "其他会话", 7, sessionId=_OTHER),
        )))
        nested = project / _SESSION / "subagents"
        nested.mkdir(parents=True)
        (nested / f"{_OTHER}.jsonl").write_bytes(_line(_claude_row("user", "子代理文件", 8, sessionId=_OTHER)))

        reader = ClaudeReader(self.root)
        records, pending = reader.scan()
        self.assertEqual(pending, [])
        self.assertEqual(list(records), [_SESSION])
        initial = records[_SESSION]
        self.assertEqual(initial.source_file, path.name)
        self.assertEqual(initial.messages, [
            {"role": "user", "text": "你好，Claude", "created_at": _TIME, "step_index": None},
            {"role": "assistant", "text": "已收到", "created_at": _TIME, "step_index": None},
        ])
        self.assertIs(reader.scan()[0][_SESSION], initial)

        follow_up = _line(_claude_row("assistant", "写完才同步", 9))
        with path.open("ab") as handle:
            handle.write(follow_up[:-1])
        records, pending = reader.scan()
        self.assertEqual(pending, [_SESSION])
        self.assertIs(records[_SESSION], initial)
        with path.open("ab") as handle:
            handle.write(follow_up[-1:])
        records, pending = reader.scan()
        self.assertEqual(pending, [])
        self.assertEqual(records[_SESSION].messages[-1]["text"], "写完才同步")

    def test_gemini_replays_tree_updates_and_ignores_internal_parts(self) -> None:
        """验证新版 JSONL 的补写、重排、移除和回退与客户端语义一致。"""
        chats = self.root / "tmp" / "demo-project" / "chats"
        chats.mkdir(parents=True)
        path = chats / "session-2026-12-08T02-03-8fb38cb7.jsonl"
        header = {"sessionId": _SESSION, "projectHash": "fixture", "kind": "main"}
        path.write_bytes(b"".join(_line(row) for row in (
            header,
            _gemini_row("a", "user", [{"text": "模型输入中的附加内容"}], displayContent="实际输入"),
            _gemini_row("b", "gemini", [{"text": "内部思考", "thought": True}, {"text": "第一次回复"}]),
            _gemini_row("c", "user", [{"functionResponse": {"response": "工具内容"}}]),
            _gemini_row("d", "user", "<session_context>恢复摘要</session_context>"),
            _gemini_row("e", "info", "恢复会话"),
        )))
        (chats / "session-subagent.jsonl").write_bytes(
            _line({**header, "sessionId": _OTHER, "kind": "subagent"}) +
            _line(_gemini_row("subagent", "gemini", "助手子代理"))
        )

        reader = GeminiReader(self.root)
        records, pending = reader.scan()
        self.assertEqual(pending, [])
        self.assertEqual(list(records), [_SESSION])
        original = records[_SESSION]
        self.assertEqual([message["text"] for message in original.messages], ["实际输入", "第一次回复"])

        updates = b"".join(_line(row) for row in (
            {"$patch": {"updates": [{"id": "b", "content": [{"text": "修订回复"}]}], "removeIds": ["c"]}},
            {"$patch": {"orderIds": ["b", "a", "d", "e"]}},
            {"$rewindTo": "d"},
            _gemini_row("f", "user", "新的追问"),
        ))
        with path.open("ab") as handle:
            handle.write(updates[:-1])
        records, pending = reader.scan()
        self.assertEqual(pending, [_SESSION])
        self.assertIs(records[_SESSION], original)
        with path.open("ab") as handle:
            handle.write(updates[-1:])
        records, pending = reader.scan()
        self.assertEqual(pending, [])
        self.assertEqual([item["text"] for item in records[_SESSION].messages], ["修订回复", "实际输入", "新的追问"])

    def test_gemini_reads_legacy_snapshot_and_prefers_newer_duplicate(self) -> None:
        """旧版 JSON 和迁移后的 JSONL 并存时，仅使用更新的会话。"""
        chats = self.root / "tmp" / "demo-project" / "chats"
        chats.mkdir(parents=True)
        snapshot = {"sessionId": _SESSION, "projectHash": "fixture", "messages": [
            _gemini_row("a", "user", "旧版本聊天"),
        ]}
        earlier = chats / f"session-{_SESSION}.json"
        # json.dump 可生成多行快照，和每行单独记录的 JSONL 区分开。
        earlier.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
        reader = GeminiReader(self.root)
        self.assertEqual(reader.scan()[0][_SESSION].messages[0]["text"], "旧版本聊天")

        migrated = chats / f"session-{_SESSION}.jsonl"
        migrated.write_bytes(_line({"sessionId": _SESSION, "projectHash": "fixture"}) + _line({
            "$set": {"messages": [_gemini_row("a", "user", "迁移后的聊天")]},
        }))
        records, pending = reader.scan()
        self.assertEqual(pending, [])
        self.assertEqual(records[_SESSION].messages[0]["text"], "迁移后的聊天")
        self.assertEqual(records[_SESSION].source_file, migrated.name)


if __name__ == "__main__":
    unittest.main()
