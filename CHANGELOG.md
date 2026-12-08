# 更新日志

## [0.10.0](https://github.com/ykljl/memoryhub/releases/tag/v0.10.0)

- 按平台汇总 Antigravity 的桌面端、IDE 与命令行入口，ChatGPT 与 Codex 各自有一行。
- 项目清单独立于会话索引，可浏览暂无归档聊天的项目。Antigravity 按项目编号关联并显示原项目名。
- 修复会话标题为空时显示内部编号的问题，优先展示原生标题或首条用户消息，并修复可逆的中文乱码。

## [0.9.0](https://github.com/ykljl/memoryhub/releases/tag/v0.9.0)

- Windows 面板使用 Edge WebView2。账号格显示编辑入口，点击外部或按 Enter 保存，Esc 取消。
- 从 Antigravity 的摘要库读取工作区和标题，从日志补录模型。已有归档支持单独重建索引。
- 项目筛选、会话列表和长聊天分页在同一个窗口内操作。

## [0.8.0](https://github.com/ykljl/memoryhub/releases/tag/v0.8.0)

- 「聊天记忆聚合来源」新增聚合状态和同步状态，账号可双击原位填写。
- 双击平台打开项目和会话。项目按消息数排行，支持按模型、月份筛选和查看正文。
- 保存来源日志中明确记录的项目与模型，兼容旧库和单文件备份。

## [0.7.0](https://github.com/ykljl/memoryhub/releases/tag/v0.7.0)

- 项目改名为 MemoryHub。新版 Windows 入口是 `MemoryHub.exe`，并继续使用已有归档、账号标注和同步设置。
- Windows 发行包和 SHA-256 校验文件按版本归档。打包前核对 Python 元数据和插件清单的版本。
- Codex 与 Claude Code 插件显示 MemoryHub，保留已有插件标识。

## [0.6.0](https://github.com/ykljl/memoryhub/releases/tag/v0.6.0)

- 在 Windows 窗口显示归档平台、账号标注和各账号的会话数。

## [0.5.0](https://github.com/ykljl/memoryhub/releases/tag/v0.5.0)

- 将个人风格档案同步到便携归档，支持通过本地 MCP 读取。

## [0.4.0](https://github.com/ykljl/memoryhub/releases/tag/v0.4.0)

- 从 Windows 窗口复制本地 MCP 配置。

## [0.3.0](https://github.com/ykljl/memoryhub/releases/tag/v0.3.0)

- 支持设置共享文件夹、检测原有归档，并在确认后合并聊天。

## [0.2.0](https://github.com/ykljl/memoryhub/releases/tag/v0.2.0)

- 提供本地 MCP 服务以及 Codex、Claude Code 的插件入口。

## [0.1.0](https://github.com/ykljl/memoryhub/releases/tag/v0.1.0)

- 发布首个 Windows 独立同步程序。
