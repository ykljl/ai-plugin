---
name: setup-shared-folder
description: 用户主动设置或更换 MemoryHub 共享文件夹时，打开 Windows 目录选择窗口，并由用户确认导入和同步。
---

# 设置共享文件夹

用户启动插件设置，或明确提出要设置或更换共享文件夹时，调用无参数的 `open_shared_folder_settings`。在工具打开的 Windows 窗口中，用户亲自选择目录、查看检测结果，以及确认是否导入和同步。工具返回窗口已打开时，告诉用户在该窗口继续。

选择目录和是否导入都由用户在 Windows 窗口确认。保持现有共享设置，直到用户完成该流程。设置窗口无法打开时，提示用户先运行新版 MemoryHub，再重试。
