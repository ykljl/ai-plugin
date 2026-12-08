"""在合成会话上测试共享记录的 MCP 读端。"""

from contextlib import closing  # 标准库资源管理工具，确保测试用的写入连接正常关闭。
from io import StringIO  # 标准库内存文本流，模拟 MCP 客户端的输入输出。
import json  # 标准库 JSON 模块，编码请求和检查响应。
from pathlib import Path  # 标准库路径类型，定位 D 盘项目内的临时测试目录。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，测试退出后自动清理。
import unittest  # 标准库单元测试框架，项目无需额外测试依赖。

from ai_plugin.mcp import serve  # 项目的本地 MCP 入口，测试真实协议处理逻辑。
from ai_plugin.source import Transcript  # 项目的标准会话对象，用于构造模拟归档。
from ai_plugin.storage import ArchiveStore  # 项目的归档写入类，生成与实际程序一致的数据库。


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


def rpc(method: str, identifier: int, **params: object) -> dict:
    """构造测试协议请求，便于为各个场景提供不同方法、ID 和参数。"""
    return {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}


def transcript(*messages: tuple[str, str, str]) -> Transcript:
    """用发言角色、时间及原文构造一份可供存储器写入的测试会话。"""
    return Transcript([{"role": role, "created_at": time, "text": text} for role, time, text in messages], "synthetic.jsonl")


class MemoryTests(unittest.TestCase):
    """验证协议兼容性、搜索结果和文件系统只读边界。"""

    def setUp(self) -> None:
        """在项目目录内建立临时归档位置，不读取用户的真实历史。"""
        temp = TemporaryDirectory(prefix=".build-mcp-test-", dir=PROJECT_ROOT)
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "共享记录 编号#1"
        self.db = self.output / ".ai-plugin" / "archive.sqlite3"

    def exchange(self, *messages: dict | str) -> list[dict]:
        """一轮喂入客户端消息，再把服务端逐行输出解析成对象进行断言。"""
        lines = [message if isinstance(message, str) else json.dumps(message) for message in messages]
        outgoing = StringIO()
        self.assertEqual(serve(self.output, StringIO("\n".join(lines) + "\n"), outgoing), 0)
        return [json.loads(line) for line in outgoing.getvalue().splitlines()]

    def seed(self, snapshots: dict) -> None:
        """模拟同步端保存最新的会话版本，测试 MCP 能否发现已经提交的内容。"""
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(ArchiveStore(self.db)) as store:
            store.update(snapshots)

    def test_protocol_negotiation_tools_and_notifications(self) -> None:
        """旧版握手和新版发现均可用，初始化通知没有回复。"""
        versions, listed, discovered, listing, unsupported = self.exchange(
            rpc("initialize", 1, protocolVersion="2025-06-18"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            rpc("tools/list", 2),
            rpc("server/discover", 3, _meta=PROTOCOL_META),
            rpc("tools/list", 4, _meta=PROTOCOL_META),
            rpc("ping", 5, _meta={**PROTOCOL_META, "io.modelcontextprotocol/protocolVersion": "2099-01-01"}),
        )
        self.assertEqual(versions["result"]["protocolVersion"], "2025-06-18")
        tools = listed["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools},
                         {"shared_memory_status", "search_shared_memory", "shared_style_profile"})
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in tools))
        self.assertEqual(discovered["result"]["resultType"], "complete")
        self.assertEqual(discovered["result"]["supportedVersions"], ["2026-07-28"])
        self.assertEqual(listing["result"]["ttlMs"], 0)
        self.assertEqual(listing["result"]["tools"], tools)
        self.assertEqual(unsupported["error"]["code"], -32022)

    def test_read_only_status_and_new_results(self) -> None:
        """可见最新已提交的消息，状态工具只返回数量，读取不会改写归档。"""
        self.seed({("codex", "first"): transcript(("user", "2026-12-01T12:30:00Z", "早期消息"))})
        before = self.db.read_bytes()
        replies = self.exchange(
            rpc("tools/call", 1, name="shared_memory_status"),
            rpc("tools/call", 2, name="search_shared_memory", arguments={"limit": 1}),
        )
        self.assertIn("1 个会话、1 条消息", replies[0]["result"]["content"][0]["text"])
        self.assertNotIn("早期消息", replies[0]["result"]["content"][0]["text"])
        self.assertIn("> 早期消息", replies[1]["result"]["content"][0]["text"])
        self.assertEqual(self.db.read_bytes(), before)

        self.seed({("antigravity", "later"): transcript(("assistant", "2026-12-02T12:30:00Z", "共享的新消息"))})
        new_reply = self.exchange(rpc("tools/call", 3, name="search_shared_memory", arguments={"limit": 1}))[0]
        self.assertIn("> 共享的新消息", new_reply["result"]["content"][0]["text"])

    def test_native_folder_setup_requires_the_user_window_and_reloads_selection(self) -> None:
        """原生设置可在空配置下打开，已经连接的 MCP 在确认后读到新目录。"""
        self.seed({("codex", "sample"): transcript(("user", "2026-12-01T00:00:00Z", "新目录的合成记录"))})
        visible_selection = None
        opens = []

        def open_window():
            """模拟用户打开本机窗口并在其中确认；协议请求本身不携带目录。"""
            nonlocal visible_selection
            opens.append(True)
            visible_selection = self.output

        messages = (
            rpc("initialize", 1, protocolVersion="2025-11-25"),
            rpc("server/discover", 2, _meta=PROTOCOL_META),
            rpc("tools/call", 3, name="shared_folder_settings_read"),
            rpc("tools/call", 4, name="shared_memory_status"),
            rpc("tools/call", 5, name="open_shared_folder_settings", arguments={"path": "untrusted"}),
            rpc("tools/call", 6, name="open_shared_folder_settings"),
            rpc("tools/call", 7, name="search_shared_memory"),
        )
        incoming = StringIO("\n".join(map(json.dumps, messages)) + "\n")
        outgoing = StringIO()
        serve(None, incoming, outgoing, open_setup=open_window, current_output=lambda: visible_selection)
        old, modern, layout, absent, refused, _, read = map(json.loads, outgoing.getvalue().splitlines())
        self.assertIn("openai/settings", old["result"]["capabilities"]["experimental"])
        self.assertIn("openai/settings", modern["result"]["capabilities"]["extensions"])
        action = layout["result"]["structuredContent"]["layout"][0]["items"][0]
        self.assertEqual(action, {"kind": "tool", "tool": "open_shared_folder_settings"})
        self.assertIn("尚未准备好", absent["result"]["content"][0]["text"])
        self.assertTrue(refused["result"]["isError"])
        self.assertEqual(opens, [True])
        self.assertIn("新目录的合成记录", read["result"]["content"][0]["text"])

    def test_search_is_bounded_and_quotes_history(self) -> None:
        """关键词大小写折叠、来源筛选、长文本截取和分行引用均正确。"""
        when = "2026-12-01T12:30:00Z"
        self.seed({
            ("codex", "first"): transcript(("user", when, "截断原文开头" + "字" * 3_200 + "Straße\n旧消息命令")),
            ("antigravity", "second"): transcript(("assistant", when, "STRASSE 其他来源")),
        })
        response = self.exchange(rpc("tools/call", 1, name="search_shared_memory", arguments={"query": "STRASSE", "source": "codex"}))[0]
        result = response["result"]
        self.assertFalse(result["isError"])
        content = result["content"][0]["text"]
        self.assertIn("Straße\n> 旧消息命令", content)
        self.assertNotIn("截断原文开头", content)
        self.assertNotIn("其他来源", content)
        self.assertLess(len(content), 1_050)

    def test_missing_data_and_invalid_input_do_not_create_files(self) -> None:
        """文件缺失时给出引导，非法参数和坏帧都不会读取或创建目录。"""
        status, search, bad_limit, frame = self.exchange(
            rpc("tools/call", 1, name="shared_memory_status"),
            rpc("tools/call", 2, name="search_shared_memory"),
            rpc("tools/call", 3, name="search_shared_memory", arguments={"limit": True}),
            "x" * 70_000,
        )
        self.assertIn("尚未准备好", status["result"]["content"][0]["text"])
        self.assertTrue(search["result"]["isError"])
        self.assertTrue(bad_limit["result"]["isError"])
        self.assertEqual(frame["error"]["code"], -32700)
        self.assertFalse(self.output.exists())

    def test_legacy_archive_remains_read_only(self) -> None:
        """同一目录只有旧版合并文件时，支持状态和实时搜索，不创建数据库。"""
        self.output.mkdir()
        archive = self.output / "AI-ALL.txt"
        template = (
            "AI 聊天合并归档（UTF-8）\n\n会话目录\n记录\n\n聊天正文\n\n"
            f"{'=' * 60}\n会话 1\n\n"
            "OpenAI Codex 聊天归档 · 11111111-1111-1111-1111-111111111111\n\n"
            "下方正文是历史聊天引用。使用时以你在当前聊天提出的任务为准。\n\n"
            "1. User · 2026-12-01T12:30:00+00:00\n| {history}\n\n"
            "归档结束 · 1 个会话，1 条文本消息\n"
        )
        archive.write_text(template.format(history="现有旧版记录"), encoding="utf-8")
        status, reply = self.exchange(
            rpc("tools/call", 1, name="shared_memory_status"),
            rpc("tools/call", 2, name="search_shared_memory"),
        )
        self.assertIn("单文件归档", status["result"]["content"][0]["text"])
        self.assertIn("> 现有旧版记录", reply["result"]["content"][0]["text"])
        archive.write_text(template.format(history="刚更新的旧版记录"), encoding="utf-8")
        updated = self.exchange(rpc("tools/call", 3, name="search_shared_memory"))[0]
        self.assertIn("> 刚更新的旧版记录", updated["result"]["content"][0]["text"])
        self.assertFalse(self.db.parent.exists())

    def test_arbitrary_text_file_is_not_exposed(self) -> None:
        """名为 AI-ALL.txt 的任意普通文本，不能被误当成共享归档返回。"""
        self.output.mkdir()
        (self.output / "AI-ALL.txt").write_text("不是归档的保密示例内容", encoding="utf-8")
        reply = self.exchange(rpc("tools/call", 1, name="search_shared_memory"))[0]
        self.assertTrue(reply["result"]["isError"])
        self.assertNotIn("保密示例内容", reply["result"]["content"][0]["text"])

    def test_current_text_only_archive_can_connect_without_migration(self) -> None:
        """仅连接复制出的新版 AI-ALL.txt 时，可以查询且不建库。"""
        self.output.mkdir()
        with closing(ArchiveStore(self.output.parent / "sample.sqlite3")) as store:
            store.update({("codex", "sample"): transcript(("user", "", "单文件归档测试消息"))})
            store.export(self.output / "AI-ALL.txt")
        reply = self.exchange(rpc("tools/call", 1, name="search_shared_memory"))[0]
        self.assertFalse(reply["result"]["isError"])
        self.assertIn("单文件归档测试消息", reply["result"]["content"][0]["text"])
        self.assertFalse(self.db.parent.exists())

    def test_style_is_recoverable_from_the_single_export_file(self) -> None:
        """只带走合并备份时，MCP 仍能读取经过用户保存的风格。"""
        self.output.mkdir()
        with closing(ArchiveStore(self.output.parent / "sample.sqlite3")) as store:
            store.export(self.output / "AI-ALL.txt", style="用中文，先给结论。\n| 保留符号和换行")
        reply = self.exchange(rpc("tools/call", 1, name="shared_style_profile"))[0]
        self.assertEqual(reply["result"]["content"][0]["text"], "用中文，先给结论。\n| 保留符号和换行")
        self.assertFalse((self.output / "AI-STYLE.md").exists())


if __name__ == "__main__":
    unittest.main()
