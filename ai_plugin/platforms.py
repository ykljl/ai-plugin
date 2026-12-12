"""将同一产品的采集入口映射到一个桌面来源。归档中的原始来源编号保持可追溯。"""

import re  # 标准库正则模块，用于校验 ChatGPT 的稳定项目编号。

PLATFORM_SOURCES = {
    "antigravity": ("antigravity", "antigravity-ide", "antigravity-cli",
                    "inbox:antigravity", "inbox:antigravity-ide", "inbox:antigravity-cli"),
    "chatgpt": ("chatgpt", "inbox:chatgpt", "codex", "inbox:codex"),
    "gemini-cli": ("gemini-cli", "inbox:gemini-cli", "inbox:gemini"),
}
_PLATFORM_BY_SOURCE = {source: platform for platform, sources in PLATFORM_SOURCES.items() for source in sources}
PLATFORM_LABELS = {"antigravity": "Google Antigravity", "chatgpt": "ChatGPT / Codex", "gemini-cli": "Gemini"}


def platform_source(source: str) -> str:
    """返回入口所属平台的显示编号；其他来源保持原编号。"""
    return _PLATFORM_BY_SOURCE.get(source, source)


def member_sources(source: str) -> tuple[str, ...]:
    """列出平台的底层归档来源，用于读取会话及最近同步状态。"""
    return PLATFORM_SOURCES.get(platform_source(source), (source,))


def chatgpt_project_key(identifier: object) -> str:
    """将 ChatGPT 项目 ID 带上平台命名空间，项目和同名的本地工作区可以共存。"""
    if isinstance(identifier, str) and re.fullmatch(r"g-p-[A-Za-z0-9_-]{1,112}", identifier):
        return "@chatgpt/" + identifier
    return ""
