# AI-Plugin

AI-Plugin 是 Windows 的本地 AI 聊天同步工具。选择一次归档文件夹，后台每秒检查已接入的来源，把可读取的聊天正文更新到同一个 `AI-ALL.txt`。文件内含目录、会话来源、发言者、时间和正文，供用户或其他 AI 作为历史资料读取。

## 安装

1. 在 [Releases](https://github.com/ykljl/ai-plugin/releases/latest) 下载 `ai-plugin-0.1.0-windows-x64.zip`。
2. 将整个 ZIP 解压到准备长期保留的文件夹，打开其中的 `AI-Plugin.exe`。发行包已包含 Python 运行时及依赖。
3. 选择聊天归档文件夹并启动同步。需要登录 Windows 后自动同步时，在界面中启用登录启动。
4. 打开所选文件夹中的 `AI-ALL.txt`。其他 AI 只需读取或上传这一份文件。网页端上传的是当时的版本，读取新增消息时需要重新上传。

归档是纯文本，保存已读取的用户和助手正文。请选择访问权限合适的文件夹。程序在本机读取和写入，原始记录保持只读。`.ai-plugin` 保存复原归档需要的数据库、同步状态以及外部连接器入口。停止或关闭单个 AI 后已保存的会话会保留。

## 同步范围

| 来源 | 文件同步方式 |
| --- | --- |
| OpenAI Codex | 读取此 Windows 用户保存的普通及 Zstandard 压缩会话，包含已归档记录。 |
| Google Antigravity | 读取桌面版、IDE 或 CLI 生成的聊天日志。 |
| Claude Code | 读取本机主会话 JSONL，按文件事件顺序保留历史正文。 |
| Gemini CLI | 读取本机常见的会话 JSON 和 JSONL，回放同一会话里的消息修改与撤回事件。 |
| 其他 AI | 通过下述本机 JSON 入口接入。产生的快照写入后，程序自动合并。 |

云端和网页 AI 的自动采集取决于该客户端是否提供可访问的事件或者使用者安装的连接器。本版本的通用入口可由具备本地写权限的程序调用。更改或停用任一来源应在该客户端或外部连接器一侧处理。

开发参考。[Codex 日志实现](https://github.com/openai/codex/blob/main/codex-rs/rollout/src/recorder.rs) · [Antigravity 聊天日志](https://antigravity.google/docs/hooks/) · [Claude Code 会话文件](https://code.claude.com/docs/en/how-claude-code-works) · [Gemini CLI 会话管理](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/session-management.md)

## 其他 AI 的本地接入

在选定的归档文件夹里，将会话快照写到 `.ai-plugin/inbox/` 下任一以 `.json` 结尾的普通文件。文件必须使用 UTF-8。

```json
{
  "schema_version": 1,
  "source": "example-ai",
  "conversation_id": "my-session-1",
  "messages": [
    {"role": "user", "text": "这是测试问题。", "created_at": "2026-01-01T08:00:00Z"},
    {"role": "assistant", "text": "这是测试回答。", "created_at": "2026-01-01T08:00:02Z"}
  ]
}
```

`source` 使用小写字母、数字和连字符，最多 40 字符。`conversation_id` 使用字母、数字、`.`、`_` 或 `-`，最多 128 字符。`created_at` 可省略，建议提供带时区的 ISO 8601 时间。每次传入该会话的完整消息列表，后续新增消息沿用同一个来源、编号和文件名。先写同目录临时文件，再用原子替换发布 `.json`。单个快照最多 32 MiB。

## 从源码运行

使用 Windows x64 和 Python 3.13.17。依赖固定为与该平台兼容的 `zstandard`。运行下面的 PowerShell 命令。

```powershell
py -3.13 --version
py -3.13 -B -m venv .venv
.\.venv\Scripts\python.exe -B -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt
.\.venv\Scripts\python.exe -B -m ai_plugin watch --output 'D:\AI-聊天归档'
```

按 `Ctrl+C` 停止命令行后台同步。将 `watch` 改为 `once` 可立即扫描一轮。命令行也可以通过 `--source 名称=路径` 选择特定来源，例如 `--source 'codex=D:\某个Codex数据目录'`。

## 学习与验证

| 模块 | 作用 |
| --- | --- |
| `ai_plugin/desktop.py` | 选择归档文件夹，控制启动和停止，配置当前用户登录启动。 |
| `ai_plugin/app.py` | 注册兼容来源，控制增量扫描和本机状态。 |
| `ai_plugin/source.py`、`ai_plugin/codex_source.py` | 读取 Antigravity 和 Codex 的文本记录。 |
| `ai_plugin/extra_sources.py` | 读取 Claude Code 与 Gemini CLI。 |
| `ai_plugin/inbox.py` | 校验其他工具交给它的 JSON 快照。 |
| `ai_plugin/storage.py` | 通过 SQLite 保存会话，再原子替换 `AI-ALL.txt`。 |

可按连接器、运行循环、存储、发布全文的顺序读代码。连接器先将不同软件的原始记录转换为一套字段。程序使用来源与会话编号去重，再用临时文件一次替换合并稿。读取者在同步过程中可以打开同一个路径。

测试使用合成会话，不需要登录任何 AI 平台。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```
