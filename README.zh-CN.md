# Windows Desktop Delta MCP

一个 Windows x64 单文件桌面服务。双击 EXE，AI 就能通过 MCP 读取窗口和控件、点击按钮、输入文字，并核验动作结果。自绘区域可按需返回离线 OCR 文字框或局部截图。[English](README.md)

## 下载与接入

1. 下载并双击 **WindowsDesktopDelta.exe**。程序包含 Python 运行时和 OCR 模型，在当前 Windows 用户桌面启动服务。[下载 EXE](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest/download/WindowsDesktopDelta.exe) · [版本和 SHA-256](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest)
2. 等窗口显示 **正在运行 · 仅本机**。默认 MCP 地址是 `http://127.0.0.1:17867/mcp`，传输方式为 **Streamable HTTP**。AI 客户端需能访问这台 Windows 电脑的本机地址。
3. 点 **复制接入提示词**，粘贴到支持配置 MCP 的 AI 客户端。也可以在客户端的 MCP 设置中选择 Streamable HTTP，粘贴窗口显示的地址。用 Codex 时，点 **复制 Codex 命令**，在 PowerShell 运行。
4. 连接后列出工具，确认能看到 `desktop_overview` 和 `inspect_window`。最小化窗口可继续运行，关闭窗口会停止服务。更换端口时先停止、修改、再启动，并更新客户端的地址。

![Windows Desktop Delta 运行中的中文界面](docs/gui-zh-CN.png)

## 语言与 OCR

界面和接入提示词支持简体中文、繁體中文、English、Русский 和 Français。首次使用跟随 Windows 显示语言。右上角可以立即切换，程序会记住选择。切换语言期间，已连接客户端可以继续使用服务。

控件返回应用实际显示的文字。自绘区域调用 `capture_region` 时，`language` 可以取 `zh-CN`、`zh-TW`、`en`、`ru` 或 `fr`，默认 `auto` 跟随启动器语言。识别俄文用随 EXE 提供的东斯拉夫语模型。即使界面使用中文，也能指定 `language="ru"` 读取俄语应用。OCR 的准确度受字号、清晰度和应用绘制方式影响。

## 从“另存为”看工具如何配合

- `desktop_overview(pid=...)` 返回指定进程的窗口，并报告当前前台句柄。`inspect_window` 可以只展开某个节点，或按区域、可操作性和分页缩小返回。
- AI 用 `act` 对控件输入文件名，读取返回值，再用新的观察编号点击保存。覆盖确认框可能随动作结果返回，也可以调用等待工具。`wait_for_output_file` 可等待目标文件与预期 SHA-256 相符。
- 对同一控件页传入 `since_version` 即可取变化，版本过期时会返回新基线。坐标点击前重新核对前台、几何位置与区域像素，焦点输入还会检查键盘焦点。

## 源码运行与验收

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[ocr]"
.\.venv\Scripts\python.exe -m desktop_core.gui
```

从仓库目录执行。原生控件和截图所需依赖可用 `pip install .` 安装。使用 stdio 的宿主可将 Python 绝对路径设为命令，参数设为 `["-m", "desktop_core.mcp_server"]`。已打包的 EXE 提供 `--mcp` 入口。

```powershell
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --visual --url http://127.0.0.1:17867/mcp
```

验收程序创建自己的测试窗口和临时文件。保持测试窗口在前台，即可验证多语言输入和 OCR、坐标点击、原生另存为、覆盖确认与最终文件散列。去掉 `--url` 可测试源码的 stdio 入口。构建说明和工具清单见[英文文档](README.md)。

本项目采用 Apache License 2.0。打包时随附依赖与 OCR 模型的授权声明。[许可证](LICENSE) · [俄文模型来源](desktop_core/ocr_models/NOTICE.md)
