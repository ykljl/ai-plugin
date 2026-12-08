"""检查安装包的版本号与 Python 代码、插件清单一致。"""

import json  # 标准库 JSON 模块，读取 Codex 和 Claude Code 的发布清单。
from pathlib import Path  # 标准库路径类型，从脚本位置定位项目根目录。
import re  # 标准库正则模块，校验发布版本格式。
import runpy  # 标准库模块执行工具，只读取项目公开的版本常量。
import sys  # 标准库运行时模块，用于输出错误与设置退出码。
import tomllib  # 标准库 TOML 解析器，读取 Python 包的元数据。


def release_version(root: Path) -> str:
    """检查项目根目录下的版本元数据，返回可以用于 ZIP 名称和 Git 标签的版本。"""
    runtime = runpy.run_path(str(root / "ai_plugin" / "__init__.py"))["__version__"]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    versions = {"pyproject.toml": project["project"]["version"]}
    for name in ("plugins/ai-plugin/plugin.json", "plugins/ai-plugin/.claude-plugin/plugin.json"):
        versions[name] = json.loads((root / name).read_text(encoding="utf-8"))["version"]

    # 正式版使用三段数字。预发行版采用 Python 和插件清单均可识别的 SemVer 写法。
    match = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:-(?:alpha|beta|rc)\.(?:0|[1-9][0-9]*))?"
    if not re.fullmatch(match, runtime):
        raise ValueError(f"Invalid release version: {runtime}")
    for name, version in versions.items():
        if version != runtime:
            raise ValueError(f"{name} declares {version}, expected {runtime}")
    return runtime


if __name__ == "__main__":
    try:
        print(release_version(Path(__file__).resolve().parents[1]))
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
