"""用合成的早期归档验证单文件兼容和完整性守卫。"""

from pathlib import Path  # 标准库路径类型，指定项目内测试目录和归档路径。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，退出时清理测试样本。
import unittest  # 标准库测试框架，检查解析结果和异常行为。

from ai_plugin.legacy_memory import read_legacy  # 项目旧版归档入口。


_ROOT = Path(__file__).resolve().parents[1]
_IDENTIFIER = "10bf8191-dea7-4804-b77c-34cb02396508"
_CONTEXT = "下方正文是历史聊天引用。使用时以你在当前聊天提出的任务为准。"


def example() -> str:
    """构造含两个应用同编号会话的旧归档，正文里有疑似分隔线。"""
    return (
        "AI 聊天合并归档（UTF-8）\n"
        "本文件含会话目录与全部已同步的聊天正文，共 2 个会话，3 条文本消息。\n"
        "\n会话目录（按最后一条消息时间从新到旧）\n"
        f"1. OpenAI Codex | {_IDENTIFIER} | 时间未知 | 2 条\n"
        f"2. Google Antigravity | {_IDENTIFIER} | 时间未知 | 1 条\n"
        "\n\n聊天正文\n"
        f"\n{'=' * 60}\n会话 1\n\n"
        f"OpenAI Codex 聊天归档 · {_IDENTIFIER}\n\n{_CONTEXT}\n\n"
        "1. User · 2026-01-01T08:00:00+00:00\n\n"
        f"| 历史问题\n| {'=' * 60}\n\n"
        "2. Assistant · 源日志已截断\n\n| 历史回答\n"
        f"\n{'=' * 60}\n会话 2\n\n"
        f"Google Antigravity 聊天归档 · {_IDENTIFIER}\n\n{_CONTEXT}\n\n"
        "1. User\n\n| 另一个来源\n"
        "\n归档结束 · 2 个会话，3 条文本消息\n"
    )


class LegacyMemoryTests(unittest.TestCase):
    """验证历史引用保持原文，并拒绝残缺归档。"""

    def test_reads_both_sources_from_the_same_file(self):
        """两个来源可以有同一编号，用户正文的分隔线仍按字面读取。"""
        with TemporaryDirectory(dir=_ROOT, prefix=".build-test-") as temporary:
            root = Path(temporary)
            (root / "AI-ALL.txt").write_text(example(), encoding="utf-8")
            self.assertEqual(read_legacy(root), [
                ("codex", _IDENTIFIER, "user", "2026-01-01T08:00:00+00:00", "历史问题\n" + "=" * 60),
                ("codex", _IDENTIFIER, "assistant", "", "历史回答"),
                ("antigravity", _IDENTIFIER, "user", "", "另一个来源"),
            ])

    def test_rejects_incomplete_and_unrecognized_input(self):
        """缺少正文末尾或使用其他标题时，不能作为共享记忆返回。"""
        with TemporaryDirectory(dir=_ROOT, prefix=".build-test-") as temporary:
            root = Path(temporary)
            path = root / "AI-ALL.txt"
            for text in (example().replace("3 条文本消息\n", "4 条文本消息\n"), "别的同名文件"):
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_legacy(root)
