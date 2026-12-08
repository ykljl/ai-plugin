"""用合成目录验证共享文件夹选择、导入确认和后台切换。"""

from pathlib import Path  # 标准库路径类型，定位项目目录和合成数据。
from tempfile import TemporaryDirectory  # 标准库临时目录工具，隔离测试数据。
from types import SimpleNamespace  # 标准库对象类型，构造探测状态和窗口替身。
import unittest  # 标准库测试框架，检查目录选择和确认流程。
from unittest.mock import Mock, patch  # 标准库测试替身工具，替换对话框和真实写入动作。

from ai_plugin import desktop  # 项目桌面模块，调用选择目录和确认函数。


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FolderSelectionTests(unittest.TestCase):
    """验证选目录后才请求确认，取消时保留当前同步。"""

    def setUp(self):
        """为每条测试创建独立目录并构造窗口，不启动 Tk 或后台进程。"""
        temp = TemporaryDirectory(prefix=".build-test-", dir=PROJECT_ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old = self.root / "原文件夹"
        self.chosen = self.root / "选择的文件夹"
        self.old.mkdir()
        self.chosen.mkdir()
        window = desktop.DesktopWindow.__new__(desktop.DesktopWindow)
        window.root = Mock()
        window.settings = desktop.DesktopSettings(self.old, True)
        window.control = Mock()
        window.control.running.return_value = False
        window.process = None
        window.switching = False
        window.stopping = False
        window.output = Mock()
        window.output.get.return_value = str(self.old)
        window.auto_start = Mock()
        window.auto_start.get.return_value = True
        window.status = Mock()
        self.window = window

    def test_existing_folder_requires_confirmation_before_import(self):
        """选中已有归档后展示数量，拒绝时不导入、切换或停止现有进程。"""
        self.window.control.running.return_value = True
        inspection = SimpleNamespace(kind="current", conversations=4, messages=23)
        with (
            patch.object(desktop.filedialog, "askdirectory", return_value=str(self.chosen)),
            patch.object(desktop, "inspect_folder", return_value=inspection) as inspect,
            patch.object(desktop.messagebox, "askyesno", return_value=False) as ask,
            patch.object(desktop, "prepare_confirmed") as prepare,
            patch.object(self.window, "_switch_to") as switch,
        ):
            self.window.choose_output()
        inspect.assert_called_once_with(self.chosen)
        self.assertEqual(ask.call_args.args[0], "合并聊天记录")
        self.assertIn("4 个会话、23 条消息", ask.call_args.args[1])
        self.assertIn("当前同步切换", ask.call_args.args[1])
        prepare.assert_not_called()
        switch.assert_not_called()
        self.window.output.set.assert_not_called()
        self.window.control.request_stop.assert_not_called()

    def test_empty_folder_can_import_and_start_after_confirmation(self):
        """空文件夹使用导入提示，收到用户同意后才准备并启动。"""
        inspection = SimpleNamespace(kind="empty", conversations=0, messages=0)
        with (
            patch.object(desktop.filedialog, "askdirectory", return_value=str(self.chosen)),
            patch.object(desktop, "inspect_folder", return_value=inspection),
            patch.object(desktop.messagebox, "askyesno") as ask,
            patch.object(desktop, "prepare_confirmed") as prepare,
            patch.object(self.window, "_switch_to") as switch,
        ):
            def confirm(*args, **kwargs):
                """模拟用户点击确认，并验证询问时仍没有导入动作。"""
                prepare.assert_not_called()
                switch.assert_not_called()
                return True

            ask.side_effect = confirm
            self.window.choose_output()
        self.assertEqual(ask.call_args.args[0], "导入聊天记录")
        self.assertIn("此文件夹还没有共享聊天记录", ask.call_args.args[1])
        prepare.assert_called_once_with(self.chosen)
        switch.assert_called_once_with(desktop.DesktopSettings(self.chosen, True), start_sync=True)

    def test_active_legacy_writer_needs_separate_read_only_confirmation(self):
        """旧同步仍在运行时，只有再次明确确认才切换到只读连接。"""
        inspection = SimpleNamespace(kind="legacy", conversations=1, messages=2)
        with (
            patch.object(desktop.filedialog, "askdirectory", return_value=str(self.chosen)),
            patch.object(desktop, "inspect_folder", return_value=inspection),
            patch.object(desktop.messagebox, "askyesno", side_effect=[True, False, True, True]) as ask,
            patch.object(desktop, "prepare_confirmed", side_effect=desktop.LegacySyncActiveError),
            patch.object(self.window, "_switch_to") as switch,
        ):
            self.window.choose_output()
            switch.assert_not_called()
            self.window.choose_output()
        self.assertEqual([call.args[0] for call in ask.call_args_list], ["合并聊天记录", "仅连接已有归档"] * 2)
        switch.assert_called_once_with(desktop.DesktopSettings(self.chosen), start_sync=False)

    def test_cancelling_picker_skips_inspection(self):
        """取消 Windows 文件夹选择时，无需读取归档或写入设置。"""
        with (
            patch.object(desktop.filedialog, "askdirectory", return_value=""),
            patch.object(desktop, "inspect_folder") as inspect,
            patch.object(desktop.messagebox, "askyesno") as ask,
            patch.object(self.window, "_switch_to") as switch,
        ):
            self.window.choose_output()
        inspect.assert_not_called()
        ask.assert_not_called()
        switch.assert_not_called()

    def test_switch_waits_for_previous_worker(self):
        """确认切换后先停止旧进程，直到其退出才启用新配置。"""
        settings = desktop.DesktopSettings(self.chosen, True)
        self.window.control.running.side_effect = [True, True, False]
        self.window.control.request_stop.return_value = True
        with patch.object(self.window, "_apply_selection") as apply_selection:
            self.window._switch_to(settings, start_sync=True)
            self.window.control.request_stop.assert_called_once_with()
            self.assertTrue(self.window.switching)
            apply_selection.assert_not_called()
            self.window.root.after.call_args.args[1]()
            self.assertFalse(self.window.switching)
            apply_selection.assert_called_once_with(settings, start_sync=True, was_running=True)
