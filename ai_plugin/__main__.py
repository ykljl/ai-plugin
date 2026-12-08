"""提供可脚本化的 Windows 同步入口，供源码安装和自动检查使用。"""

import argparse  # 标准库命令行模块，解析运行模式和目录。
from pathlib import Path  # 标准库路径类型，接受 Windows 路径。
import sqlite3  # 标准库数据库模块，识别本地状态文件的启动错误。

from .app import report_error, run  # 项目运行模块，执行同步并输出失败状态。
from .mcp import serve  # 项目 MCP 服务，向本地 AI 提供只读记忆查询。
from .stdio import mcp_streams  # 项目管道模块，将客户端提供的标准输入输出统一成 UTF-8。


def main() -> int:
    """运行一次同步或持续同步，返回供调用方检查的进程退出码。"""
    parser = argparse.ArgumentParser(description="将多个本机 AI 的聊天实时归档为一份文本。")
    parser.add_argument("mode", choices=("once", "watch", "mcp"), help="扫描一次、持续同步或提供只读 MCP")
    parser.add_argument("--output", type=Path, required=True, help="归档文件夹")
    parser.add_argument("--source", action="append", metavar="名称=目录", help="只读取显式指定的来源，可多次指定")
    args = parser.parse_args()

    sources = None
    if args.source:
        sources = {}
        for item in args.source:
            name, separator, directory = item.partition("=")
            if not separator or not name.strip() or not directory.strip():
                parser.error("--source 需要使用 名称=目录 的格式。")
            sources[name] = Path(directory)

    try:
        if args.mode == "mcp":
            with mcp_streams() as (reader, writer):
                return serve(args.output, reader, writer)
        return run(args.output, once=args.mode == "once", sources=sources)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        return report_error(error)


if __name__ == "__main__":
    raise SystemExit(main())
