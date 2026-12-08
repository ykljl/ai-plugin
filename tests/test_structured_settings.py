"""核对插件详情页按钮的协议形状和参数限制。"""

import unittest  # 标准库测试框架，在测试中检查设置工具的返回值。
from unittest.mock import Mock  # 标准库替身对象，用于替换实际弹窗。

from ai_plugin.structured_settings import (  # 项目设置协议帮助函数，测试不启动 Windows 界面。
    OPEN_SETTINGS,
    READ_SETTINGS,
    UPDATE_SETTINGS,
    settings_capability,
    settings_result,
    settings_tools,
)


class StructuredSettingsTests(unittest.TestCase):
    def test_details_layout_displays_a_native_button(self):
        """详情页返回工具按钮，设置读取不会打开本机窗口。"""
        opener = Mock()
        tools = {tool["name"]: tool for tool in settings_tools()}
        self.assertEqual(settings_capability(), {"readTool": READ_SETTINGS, "updateTool": UPDATE_SETTINGS})
        self.assertEqual(tools[OPEN_SETTINGS]["title"], "设置共享文件夹")
        result = settings_result(READ_SETTINGS, {}, opener)
        self.assertEqual(result["content"], [])
        self.assertEqual(result["structuredContent"]["values"], {})
        self.assertEqual(result["structuredContent"]["layout"], [{
            "kind": "group", "title": "共享文件夹", "items": [{"kind": "tool", "tool": OPEN_SETTINGS}],
        }])
        opener.assert_not_called()

    def test_only_an_argument_free_button_can_open_setup(self):
        """路径只能由用户在本机窗口选择，协议参数无法代替选择或确认。"""
        opener = Mock()
        self.assertTrue(settings_result(OPEN_SETTINGS, {"path": "path-from-model"}, opener)["isError"])
        self.assertTrue(settings_result(UPDATE_SETTINGS, {"set": {"folder": "path-from-model"}}, opener)["isError"])
        opener.assert_not_called()
        self.assertEqual(settings_result(UPDATE_SETTINGS, {"set": {}}, opener)["structuredContent"], {"values": {}})
        self.assertFalse(settings_result(OPEN_SETTINGS, {}, opener).get("isError", False))
        opener.assert_called_once_with()

    def test_launcher_error_does_not_disclose_local_paths(self):
        """将系统启动异常转换成可恢复提示，不输出异常中的目录。"""
        opener = Mock(side_effect=OSError("private-folder"))
        result = settings_result(OPEN_SETTINGS, {}, opener)
        self.assertTrue(result["isError"])
        self.assertNotIn("private-folder", result["content"][0]["text"])
