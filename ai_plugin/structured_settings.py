"""提供 Codex 插件详情页可识别的结构化设置按钮。"""

from collections.abc import Callable  # 标准库回调类型，设置工具只负责请求打开本地窗口。


READ_SETTINGS = "shared_folder_settings_read"
UPDATE_SETTINGS = "shared_folder_settings_update"
OPEN_SETTINGS = "open_shared_folder_settings"


def settings_capability() -> dict:
    """返回 MCP 主机获取和更新结构化设置所需的工具名称。"""
    return {"readTool": READ_SETTINGS, "updateTool": UPDATE_SETTINGS}


def settings_tools() -> list[dict]:
    """声明详情页的设置工具和用户点击的入口，均不接受目录路径。"""
    empty_arguments = {"type": "object", "properties": {}, "additionalProperties": False}
    return [
        {
            "name": READ_SETTINGS,
            "description": "返回共享文件夹设置的详情页布局。",
            "inputSchema": empty_arguments,
            "outputSchema": {
                "type": "object",
                "properties": {
                    "schema": {"type": "object"},
                    "values": {"type": "object"},
                    "layout": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["schema", "values"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": UPDATE_SETTINGS,
            "description": "同步详情页的设置属性。本插件使用本机窗口确认目录变更。",
            "inputSchema": {
                "type": "object",
                "properties": {"set": empty_arguments},
                "required": ["set"],
                "additionalProperties": False,
            },
            "outputSchema": {
                "type": "object",
                "properties": {"values": empty_arguments},
                "required": ["values"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": OPEN_SETTINGS,
            "title": "设置共享文件夹",
            "description": "应用户明确要求打开 Windows 目录选择窗口。是否导入和开始同步由用户在窗口中确认。",
            "inputSchema": empty_arguments,
            "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        },
    ]


def settings_result(name: str, args: dict, open_setup: Callable[[], None]) -> dict:
    """处理设置工具请求，先校验参数，再在用户主动触发时请求打开窗口。"""
    if name == READ_SETTINGS and not args:
        # 详情页只有操作按钮，不给 MCP 客户端回传用户的本地文件夹路径。
        return {"content": [], "structuredContent": {
            "schema": {"type": "object", "properties": {}},
            "values": {},
            "layout": [{
                "kind": "group",
                "title": "共享文件夹",
                "items": [{"kind": "tool", "tool": OPEN_SETTINGS}],
            }],
        }}
    if name == UPDATE_SETTINGS and args == {"set": {}}:
        return {"content": [], "structuredContent": {"values": {}}}
    if name == OPEN_SETTINGS and not args:
        try:
            open_setup()
        except (OSError, ValueError):
            message = "暂时无法打开设置窗口。请先运行新版 MemoryHub，再重试。"
        else:
            return {"content": [{"type": "text", "text": "已打开 Windows 设置窗口，请选择文件夹并确认是否导入和同步。"}]}
    else:
        message = "请使用「设置共享文件夹」按钮，并在 Windows 窗口中选择目录。"
    return {"content": [{"type": "text", "text": message}], "isError": True}
