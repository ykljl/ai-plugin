"""使用 Windows 子进程验证 MCP 标准流的 UTF-8 编解码。"""

import json  # 标准库 JSON 模块，构造实际的按行请求与响应。
from pathlib import Path  # 标准库路径类型，用于定位 Python 无窗口解释器。
import subprocess  # 标准库进程模块，创建带管道的隐藏子进程。
import sys  # 标准库运行时模块，获取当前 Python 可执行文件。
import unittest  # 标准库测试框架，检查两个入口返回等价的协议行。


ROOT = Path(__file__).resolve().parents[1]
CHILD = """
import json
from ai_plugin.stdio import mcp_streams
with mcp_streams() as (reader, writer):
    request = json.loads(reader.readline())
    response = {"echo": request["text"]}
    writer.write(json.dumps(response, ensure_ascii=False) + "\\n")
"""


class StdioTests(unittest.TestCase):
    """验证两种 Python 程序都能通过继承的管道交换一条 UTF-8 消息。"""

    def test_utf8_roundtrip_from_console_and_windowed_python(self):
        """中文与补充平面字符按原字节传输，输出只有一条协议行。"""
        python = Path(sys.executable)
        python_windowed = python.with_name("pythonw.exe")
        if not python_windowed.is_file():
            self.skipTest("当前 Python 安装没有 pythonw.exe。")
        payload = "共享记录，中文和表情 😀"
        request = (json.dumps({"text": payload}, ensure_ascii=False) + "\n").encode("utf-8")
        expected = (json.dumps({"echo": payload}, ensure_ascii=False) + "\n").encode("utf-8")

        for executable in (python, python_windowed):
            with self.subTest(executable=executable.name):
                child = subprocess.run(
                    [str(executable), "-B", "-c", CHILD],
                    cwd=ROOT,
                    input=request,
                    capture_output=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(child.returncode, 0, child.stderr)
                self.assertEqual(child.stdout, expected)
                self.assertEqual(child.stderr, b"")
