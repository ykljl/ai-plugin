# MemoryHub

MemoryHub 原名 AI-Plugin。已有共享归档和已安装插件的标识可继续使用。

MemoryHub 由 Windows 同步程序和本地 MCP 读取服务组成。选择一次归档文件夹，后台每秒检查已接入的来源，把可读取的聊天正文更新到同一个 `AI-ALL.txt`。支持本地 stdio MCP 的 AI 客户端可以通过工具查找这份归档中的历史消息，随后调用时读取当时的最新记录。

## 安装独立 Windows 程序

1. 在 [Releases](https://github.com/ykljl/memoryhub/releases/latest) 下载 Windows x64 ZIP。
2. 将整个 ZIP 解压到准备长期保留的文件夹，打开其中的 `MemoryHub.exe`。发行包含 Python 运行时和前端资源。Windows 使用已安装的 Edge WebView2 Runtime 承载新版面板。
3. 选择共享文件夹。程序检测已有记录，再询问是否导入本机聊天并开始同步。需要登录 Windows 后自动同步时，在界面中启用登录启动。
4. 打开所选文件夹中的 `AI-ALL.txt`。其他 AI 只需读取或上传这一份文件。网页端上传的是当时的版本，读取新增消息时需要重新上传。

归档是纯文本，保存已读取的用户和助手正文。请选择访问权限合适的文件夹。程序在本机读取和写入，原始记录保持只读。`.ai-plugin` 保存复原归档需要的数据库、同步状态以及外部连接器入口。停止或关闭单个 AI 后已保存的会话会保留。

从 AI-Plugin 升级时，用新版窗口读取现有共享设置。如果旧版后台正在运行，依次点击「停止同步」和「保存并启动」。手动配置了 MCP 的客户端可从新版窗口重新复制配置，以更新程序路径。

## 聊天记忆聚合来源

主窗口列出内置和已接入的平台。Antigravity 的桌面、IDE 和命令行入口汇入一个平台。ChatGPT 和 Codex 共用一个平台入口，会话保留原始来源标识。Gemini CLI 的归档统一显示在 Gemini 下。「已聚合」表示共享目录已保存该平台的聊天。记忆同步状态分为「未同步」「实时同步中」「已停止同步」三种。后台正在读取的平台显示实时同步，先前保存的聊天在同步停止后仍可打开。仅用 MCP 读取记忆的客户端需另接入聊天写入，才会产生该平台的归档。

点击「账号」格里的铅笔入口即可填写名称。按 Enter 或点击格外会保存并结束编辑，按 Esc 取消。多个账号以逗号分隔。连接器提供账号时，程序会自动显示。您手动填写的平台账号名称优先显示，会话原有的账号归属保持原样。账号字段保留在共享文件夹的 `.ai-plugin` 内。

点击平台名称打开详情。左侧按每个项目的已归档消息总数排行。选择项目后，右侧可以按模型和年月筛选会话，并按最近消息时间、消息数或模型排列。选择会话会打开聊天正文。会话使用过多个已识别模型时，可通过任一模型找到它。项目或模型信息由原始日志提供，缺少时显示「未识别项目」或「未识别模型」。

项目清单与聊天归档可独立显示。Antigravity 从本机项目配置读取项目，即使项目还没有本地聊天也会列出。ChatGPT 可读取共享目录中 `.ai-plugin/chatgpt-projects.json` 的项目清单快照，格式为 `[{"id":"g-p-example","name":"项目名"}]`。项目清单包含名称和编号。ChatGPT 的聊天如需显示，由导出或连接器另行归档。连接器在 `source: "chatgpt"` 的会话快照中提供 `project_id`，可按稳定编号映射到项目。

现有 SQLite 归档和仅有 `AI-ALL.txt` 的目录都可以打开详情。选择已有目录后，可点击「更新归档索引」补录项目和模型。此按钮只扫描可读的本机来源并更新已归档会话的索引，聊天正文保持原样。同步进行时后台会更新索引。Antigravity 项目来自会话摘要中的工作区，模型来自日志中的模型步骤。

## 保持后台停止，手动更新历史

先在 Windows WebView2 面板选好共享文件夹。若后台正在运行，先点「停止同步」。下列操作都先显示来源、目的地和记录数量。确认后，已有的 `AI-ALL.txt` 会按内容摘要备份到共享目录的 `.ai-plugin/import-backups/`。取消不会写入归档。以上备份含私密正文，应与归档一同保护。

- **导入 ChatGPT**　解压[从 ChatGPT 导出的数据](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data)，选择直接包含 `conversations.json` 或 `conversations-000.json` 等连续分片的文件夹。每次只放一份导出。程序按 `current_node` 沿父节点还原当前分支，只取可见的用户和助手文字。媒体文件、其他分支、工具事件和内部摘要跳过。单个文件上限 128 MiB，整批上限 512 MiB。后续网页聊天需要重新导出或接入快照。
- **单次更新本机对话**　只读取 Codex 和 Google Antigravity 的本机来源，不改原软件日志，不开启定时任务。两份 Antigravity 日志都损坏时，仅读取能通过同一会话数据库中步骤、角色和文字核对的完整行，界面保留待核对提示。
- **合并规则**　按来源和会话编号定位历史，同一会话按角色、UTC 秒、原文和出现次序去重。旧快照缺少的已归档消息会留下。两个不同编号的会话即使内容相似也保留。使用导出的稳定项目编号或明确的 Codex 工作区关联项目，找不到对应关系时保留原路径或显示「未识别项目」。
- **携带索引**　单个 `AI-ALL.txt` 保存可读正文与风格。要完整迁移项目、账号别名、标题与模型索引，请停止同步后备份整个共享目录。单文件恢复的读取上限为 256 MiB。

## 备份与恢复个人风格

在独立程序点「编辑风格档案」，把想带走的语气、详略、输出格式、回答示例和各平台自定义指令保存到共享文件夹里的 `AI-STYLE.md`。后台监视这个文件，保存后会把风格和聊天一起写进 `AI-ALL.txt`。将合并文件复制到另一个目录后，程序仍能读取其中的风格档案。单独编辑风格文档时，请使用 UTF-8，最大 32 KiB。

换用新 AI 时，可以上传 `AI-ALL.txt` 或请已接入 MCP 的 AI 调用 `shared_style_profile`。例如「读取我的个人风格档案，按我保存的语气和输出格式回答。需要核对示例时再查历史聊天」。

聊天归档包含本机能够读取的文本。各平台账号里的个性化设置需要复制到风格档案，模型内部的个性无法作为文件导出。其他 AI 的聊天可通过本项目支持的日志适配器或下述 JSON 入口接入。

## 在 AI 软件中接入共享记忆

先打开 v0.12.0 或更新版 `MemoryHub.exe` 一次，让插件找到本地程序。之后同一台 Windows 电脑上的客户端可以复用一个共享文件夹。读取服务由 AI 客户端按需启动，通过本地标准输入输出通信。同步程序可以独立在后台接收新记录。

### Codex 桌面客户端

1. 在「设置 → 插件 → 添加 → 添加插件市场」中，将「来源」填为 `ykljl/memoryhub`，「Git 引用」填 `v0.12.0`，「稀疏路径」留空。
2. 安装或更新 **MemoryHub 共享记忆**。在插件详情页的「共享文件夹」区域点击「设置共享文件夹」，然后在 Windows 窗口里选择目录。支持这一功能的 Codex 客户端会显示原生按钮。 [结构化插件设置](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#structured-settings)
3. 也可以开启插件安装后的设置引导，或在聊天中输入「打开共享文件夹设置」。在本机窗口确认后，再使用「在共享记忆里查我之前关于某个项目的记录」查询历史。

Codex CLI 也可以安装这个市场和插件。 [Codex 插件命令](https://learn.chatgpt.com/docs/developer-commands)

如果已经把 `ai-plugin` 市场固定到旧版，先移除原市场来源，再用新仓库地址添加。原市场和插件的内部标识仍是 `ai-plugin`，因此下方的安装标识与之前相同。

```powershell
codex plugin marketplace add ykljl/memoryhub --ref v0.12.0
codex plugin add ai-plugin@ai-plugin
```

### 选择目录后会发生什么

- **发现已有 MemoryHub 归档**时，界面显示会话和消息数量，并询问是否导入本机聊天、与已有记录合并，再开始同步。
- **未发现共享归档**时，界面询问是否导入本机已识别的聊天，在该目录建立归档并开始同步。
- 取消时保留之前选定的文件夹。旧格式的归档会在迁移前备份。如果检测到旧同步器正在写这个文件夹，可以选择「仅连接已有归档」继续读取。

### Claude Code

在终端中添加同一个 GitHub 市场并安装插件，随后开始新会话。Windows 同步程序仍只需设置一次。 [Claude Code 市场说明](https://code.claude.com/docs/en/plugins/create-marketplace)

```powershell
claude plugin marketplace add ykljl/memoryhub
claude plugin install ai-plugin@ai-plugin
```

### 其他支持本地 MCP 的客户端

在独立程序设置共享文件夹后，点击「复制 MCP 配置」，将生成的 JSON 粘贴到支持本地 stdio 的 AI 客户端设置。配置已经包含本机程序和设置文件的绝对路径。客户端再次查询时会使用程序最后保存的共享文件夹。

手动配置时，可将下例的路径改成你解压后保留的 `MemoryHub.exe` 路径。具体界面依客户端而异。 [MCP 本地传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

```json
{
  "mcpServers": {
    "shared-memory": {
      "command": "D:\\Apps\\MemoryHub\\MemoryHub.exe",
      "args": ["--mcp"]
    }
  }
}
```

查询会返回选中的历史片段，客户端可将这些片段用于当前聊天。每次查询读取本机最新状态，AI 是否主动查询取决于客户端和当前任务。云端或网页客户端需要自身支持的连接方式才能访问本地记录。

如果已有早期同步器持续写入兼容的 `AI-ALL.txt`，可以用「仅连接已有归档」使 MCP 读取原来的记录。

## 同步范围

| 来源 | 文件同步方式 |
| --- | --- |
| ChatGPT | 手动选择原生导出目录，或从连接器接收快照。 |
| OpenAI Codex | 读取此 Windows 用户保存的普通及 Zstandard 压缩会话，包含已归档记录。 |
| Google Antigravity | 读取桌面版、IDE 或 CLI 生成的聊天日志。 |
| Claude Code | 读取本机主会话 JSONL，按文件事件顺序保留历史正文。 |
| Gemini | 读取 Gemini CLI 的本机 JSON、JSONL 日志和外部快照。Gemini 网页聊天不会随命令行入口自动导入。 |
| 其他 AI | 通过下述本机 JSON 入口接入。产生的快照写入后，程序自动合并。 |

聊天自动采集依赖原应用可读取的日志或事件。加入本地 MCP 可查询共享记录。如果新 AI 也要写入记录，需要它提供受支持的日志格式，或由连接器把会话快照写入下述入口。

开发参考。[Codex 日志实现](https://github.com/openai/codex/blob/main/codex-rs/rollout/src/recorder.rs) · [Antigravity 聊天日志](https://antigravity.google/docs/hooks/) · [Claude Code 会话文件](https://code.claude.com/docs/en/how-claude-code-works) · [Gemini CLI 会话管理](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/session-management.md)

## 其他 AI 的本地接入

在选定的归档文件夹里，将会话快照写到 `.ai-plugin/inbox/` 下任一以 `.json` 结尾的普通文件。文件必须使用 UTF-8。

```json
{
  "schema_version": 1,
  "source": "example-ai",
  "account": "工作账号",
  "project": "演示项目",
  "model": "example-model",
  "conversation_id": "my-session-1",
  "messages": [
    {"role": "user", "text": "这是测试问题。", "created_at": "2026-01-01T08:00:00Z"},
    {"role": "assistant", "text": "这是测试回答。", "created_at": "2026-01-01T08:00:02Z"}
  ]
}
```

`source` 使用小写字母、数字和连字符，最多 40 字符。`conversation_id` 使用字母、数字、`.`、`_` 或 `-`，最多 128 字符。`created_at` 可省略，建议提供带时区的 ISO 8601 时间。每次传入该会话的完整消息列表，后续新增消息沿用同一个来源、编号和文件名。`account` 可省略，填写最多 80 个字符的账号别名。若连接器提供多个账号，请令每个会话编号在整个来源内唯一，例如带上稳定的账号标识。请勿在账号字段中写入密码或访问令牌。`project` 和 `model` 可选，分别表示项目名称和默认模型。单条助手消息也可以填写 `model`，为该条消息指定实际模型。先写同目录临时文件，再用原子替换发布 `.json`。单个快照最多 32 MiB。

## 从源码运行

使用 Windows x64 和 Python 3.13.17。依赖固定为与该平台兼容的 `zstandard`。运行下面的 PowerShell 命令。

```powershell
py -3.13 --version
py -3.13 -B -m venv .venv
.\.venv\Scripts\python.exe -B -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt
.\.venv\Scripts\python.exe -B -m ai_plugin watch --output 'D:\AI-聊天归档'
```

按 `Ctrl+C` 停止命令行后台同步。将 `watch` 改为 `once` 可立即扫描一轮。命令行也可以通过 `--source 名称=路径` 选择特定来源，例如 `--source 'codex=D:\某个Codex数据目录'`。

例如从已解压的 ChatGPT 文件夹更新一次，执行 `python -m ai_plugin once --output 'D:\AI-聊天归档' --source 'chatgpt=D:\导出\ChatGPT'`。命令行会直接写入指定的归档，使用前请备份。将 `once` 换成 `watch` 可检测本地导出文件的替换，程序不会登录云端账号。

## 发布 Windows 版本

源代码由 Git 管理，每次发布用 `vX.Y.Z` 标签对应一个提交。Windows ZIP 与 SHA-256 校验文件一起上传到 GitHub Releases。本地也按同一个版本号保留发行包。 [SemVer 版本规范](https://semver.org/spec/v2.0.0.html) · [GitHub Releases 文档](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)

```text
dist/
├── v0.6.0/
│   ├── ai-plugin-0.6.0-windows-x64.zip
│   └── SHA256SUMS.txt
└── v0.7.0/
    ├── memoryhub-0.7.0-windows-x64.zip
    └── SHA256SUMS.txt
```

1. 更新 `ai_plugin/__init__.py`、`pyproject.toml` 和两个插件清单中的版本，并在 `CHANGELOG.md` 记录用户可见的改动。修复可用补丁号，例如 `0.7.1`。兼容新功能可用次版本号，例如 `0.8.0`。预发行版本可用 `0.8.0-beta.1`。
2. 在 PowerShell 执行下面的检查和打包命令。构建脚本核对版本声明，再将成品放入 `dist/vX.Y.Z/`。已经存在的版本目录会受到保护。

   ```powershell
   py -3.13 -B -m unittest discover -s tests -v
   .\packaging\build-windows.ps1
   ```

3. 给当前提交打同版本的 Git 标签。创建 GitHub Release 草稿，上传本地的 ZIP 和 `SHA256SUMS.txt`，核对安装包后发布。预发行版本在 GitHub 标记为 pre-release。下一次修改使用新版本号，方便追踪、复现与回退。
4. 下载后可在 PowerShell 运行 `Get-FileHash -Algorithm SHA256 -LiteralPath .\memoryhub-0.7.0-windows-x64.zip`，将输出与 `SHA256SUMS.txt` 比较。

打包脚本将依赖、构建缓存和临时文件放进项目的 `.build/`。`dist/` 与 `.build/` 都由 Git 忽略。历史发行包保留当时的名称，方便对照原 Release 和原始校验值。

## 学习与验证

新版界面采用 Edge WebView2、HTML/CSS/JavaScript 和本地 Python 桥接。前端资源随发行包解压，应用窗口无需启动 HTTP 服务。页面将聊天内容作为文本渲染。没有 WebView2 时可使用兼容窗口。

从源码运行新版桌面面板，可先在 PowerShell 执行 `.\\packaging\\build-windows.ps1 -PrepareOnly`，按锁定版本在 `.build/venv` 安装所有依赖，再执行 `.\\.build\\venv\\Scripts\\python.exe -B desktop_entry.py`。

| 模块 | 作用 |
| --- | --- |
| `ai_plugin/desktop.py` | 选择归档文件夹，控制启动和停止，配置当前用户登录启动。 |
| `ai_plugin/source_inventory.py` | 读取数据库中各平台的会话数量，保留账号标注的来源。 |
| `ai_plugin/conversation_browser.py` | 用只读查询提供项目、会话索引和聊天正文。 |
| `ai_plugin/antigravity_index.py` | 只读会话摘要并按会话编号还原工作区和标题。 |
| `ai_plugin/web_panel.py` 与 `ai_plugin/web/` | 连接 WebView2 面板与 Python 本地方法，处理账号编辑和会话浏览。 |
| `ai_plugin/browser_window.py` | 显示项目消息数排行、模型与时间筛选和会话内容。 |
| `ai_plugin/app.py` | 注册兼容来源，控制增量扫描和本机状态。 |
| `ai_plugin/source.py`、`ai_plugin/codex_source.py` | 读取 Antigravity 和 Codex 的文本记录。 |
| `ai_plugin/extra_sources.py` | 读取 Claude Code 与 Gemini CLI。 |
| `ai_plugin/chatgpt_export.py`、`ai_plugin/manual_import.py` | 校验分片与会话树，预览、备份、单向合并。 |
| `ai_plugin/codex_index.py`、`ai_plugin/project_catalog.py` | 读取原始标题、稳定编号和工作区目录，合并项目清单。 |
| `ai_plugin/antigravity_recovery.py` | 仅在双日志损坏时核对已有可读行。 |
| `ai_plugin/inbox.py` | 校验其他工具交给它的 JSON 快照。 |
| `ai_plugin/storage.py` | 通过 SQLite 保存会话，再原子替换 `AI-ALL.txt`。 |
| `ai_plugin/mcp.py`、`ai_plugin/stdio.py` | 响应本地 MCP 请求，读取实时归档并返回相关片段。 |
| `ai_plugin/structured_settings.py`、`ai_plugin/setup_bridge.py` | 为 Codex 插件详情页提供设置按钮，并打开 Windows 设置窗口。 |
| `ai_plugin/archive_setup.py` | 检测选定目录，确认后迁移旧文件和备份原始内容。 |
| `ai_plugin/legacy_memory.py` | 只读解析兼容的旧版 `AI-ALL.txt`。 |
| `.agents/plugins/marketplace.json`、`plugins/ai-plugin/` | 为 Codex 描述插件市场、读取工具和使用技能。 |

可按连接器、运行循环、存储、发布全文的顺序读代码。连接器先将不同软件的原始记录转换为一套字段。程序使用来源与会话编号去重，再用临时文件一次替换合并稿。读取者在同步过程中可以打开同一个路径。

可以跟着新增的「聊天同步来源」读一遍完整数据流：

1. 从 `inbox.py` 的 `_decode_snapshot` 开始。它把可选的 `account` 校验后存进 `Transcript`，不同来源的会话从这里用同一结构进入同步流程。
2. 看 `storage.py` 的 `ArchiveStore.update`。归档正文和账号标注在同一个 SQLite 事务提交。旧数据库在首次同步时补建账号表。
3. 看 `source_inventory.py` 的 `_database_counts`。SQL 以平台和账号分组，用左连接保留没有账号的会话。手动别名另存，避免把整个平台的历史误归到某个账号。
4. 看 `desktop.py` 的 `refresh_sources`。Tk 的 `after` 定时读取统计，文件有变化时就能更新来源列表。

测试使用合成会话，无需登录任何 AI 平台。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```
