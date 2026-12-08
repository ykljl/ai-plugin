"""PyInstaller 用此入口生成 Windows 独立桌面程序。"""

from ai_plugin.desktop import main  # 项目桌面模块，根据参数启动设置窗口或后台同步。


if __name__ == "__main__":
    raise SystemExit(main())
