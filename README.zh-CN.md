# Windows Desktop Delta MCP

一个 Windows x64 单文件桌面服务。首次双击 EXE，AI 即可通过只读 MCP 按窗口读取控件、在快照里查找、分段取正文，再按需获取变化。自绘区域支持离线 OCR 和局部截图。[English](README.md)

## 下载与接入

1. 下载并双击 **WindowsDesktopDelta.exe**。程序包含 Python 运行时和 OCR 模型，在当前 Windows 用户桌面启动服务。[下载 EXE](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest/download/WindowsDesktopDelta.exe) · [版本和 SHA-256](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest)
2. 等窗口显示 **正在运行 · 仅本机**。默认只读地址为 `http://127.0.0.1:17867/read-only/mcp`，传输方式为 **Streamable HTTP**。AI 客户端需能访问这台 Windows 电脑的本机地址。
3. 点 **复制接入提示词**，粘贴到支持配置 MCP 的 AI 客户端。也可以在客户端的 MCP 设置中选择 Streamable HTTP，粘贴窗口显示的地址。用 Codex 时，点 **复制 Codex 命令**，在 PowerShell 运行。
4. 连接后列出工具，确认能看到 `desktop_overview` 和 `inspect_window`。最小化窗口可继续运行，关闭窗口会停止服务。更换端口时先停止、修改、再启动，并更新客户端的地址。

![Windows Desktop Delta 运行中的中文界面](docs/gui-zh-CN.png)

只读地址提供 11 个工具。要允许 AI 点击、输入或调用控件，请先停止服务，勾选 **允许桌面操作** 并重新启动，将操作客户端接到 `/mcp`，即可使用全部 14 个工具。程序会记住勾选状态。同一端口的 `/read-only/mcp` 始终只注册读取工具。关闭桌面操作时，旧地址 `/mcp` 也可以继续用于读取。

## 语言与 OCR

界面和接入提示词支持简体中文、繁體中文、English、Русский 和 Français。首次使用跟随 Windows 显示语言。右上角可以立即切换，程序会记住选择。切换语言期间，已连接客户端可以继续使用服务。

控件返回应用实际显示的文字。自绘区域调用 `capture_region` 时，`language` 可以取 `zh-CN`、`zh-TW`、`en`、`ru` 或 `fr`，默认 `auto` 跟随启动器语言。识别俄文用随 EXE 提供的东斯拉夫语模型。即使界面使用中文，也能指定 `language="ru"` 读取俄语应用。OCR 的准确度受字号、清晰度和应用绘制方式影响。

## 读取网页、富文本和导出文档

1. 用 `desktop_overview` 选定窗口。调用 `inspect_window(hwnd=…, pid=…, limit=1)` 即可取得 `observation_id`。即使首次只返回一条，仍可查找整棵已采集的窗口树。
2. 调用 `find_controls(observation_id=…, role="Document")` 找正文节点，或用 `query` 搜控件文字。传 `root_id` 只搜指定子树。查找在已有快照中完成，保持窗口焦点与滚动位置。
3. 对目标节点调用 `read_element_text(observation_id=…, element_id=…, limit=1500)`。下一段带回 `text_id` 和 `next_offset`，即可续读同一份文本。返回值注明来源，包括 UIA 文本接口、原生 RichEdit 或已观察到的文档子树文字。实时 H5 读取范围取决于应用向 Windows 暴露的内容。

首次通过 UIA 观察 Chromium 窗口时，如果只见窗口外壳，或文档节点下面还没有实际内容，MCP 等 350 毫秒，在同一窗口再采样一次。已有内容立即返回。结果带 `web_content` 和 `samples_this_call`，复用已有快照时采样次数为零。第二次仍空会报告本次所见。如果上层正在等某项业务内容，可带版本调用 `wait_for_control_change`。

要读导出的 HTML 或 DCWriter XML，可在启动器里选择一份本地文件（最大 16 MiB）。先调 `read_export()` 取得 `document_id`，再按章节、文字块、字段或表格单元格取数。例如 `kind="cell", table=1, row=2, column=1` 读取第一张表第二行第一格。分页使用返回的 `next`。切换文件后，旧编号失效。MCP 客户端通过编号读取已选文件。

## 从“另存为”看工具如何配合

- `desktop_overview(pid=...)` 返回指定进程的窗口，并报告当前前台句柄。`inspect_window` 可以只展开某个节点，或按区域、可操作性和分页缩小返回。
- 开启操作并连接 `/mcp` 后，AI 用 `act` 对控件输入文件名，读取返回值，再用新的观察编号点击保存。覆盖确认框可能随动作结果返回，也可以调用等待工具。`wait_for_output_file` 可等待目标文件与预期 SHA-256 相符。
- 对同一控件页传入 `since_version` 即可取变化，版本过期时会返回新基线。坐标点击前重新核对前台、几何位置与区域像素，焦点输入还会检查键盘焦点。

## 源码运行与验收

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[ocr]"
.\.venv\Scripts\python.exe -m desktop_core.gui
```

从仓库目录执行。不需要 OCR 时可用 `pip install .`。使用只读 stdio 的宿主可将 Python 绝对路径设为命令，参数设为 `["-m", "desktop_core.mcp_server", "--read-only"]`，也可直接调用 EXE 并传 `["--mcp", "--read-only"]`。旧的 `--mcp` 调用保留操作能力。GUI 和 stdio 启动时均可用 `--document 路径` 选定一份导出文件。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m examples.run_mcp_read_smoke --url http://127.0.0.1:17867/read-only/mcp --browser "C:\Program Files\Google\Chrome\Application\chrome.exe"
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --visual --url http://127.0.0.1:17867/mcp
```

读取验收使用真实 Windows RichEdit 控件；传入 Chrome 或 Edge 路径时，还会在独立浏览器配置中验证合成 H5 页。操作验收使用启用操作的服务，创建自己的测试窗口和临时文件。保持该测试窗口在前台，可验证多语言输入和 OCR、坐标点击、原生另存为、覆盖确认与最终文件散列。去掉 `--url` 可测试源码的 stdio 入口。[构建说明与工具清单](README.md)

本项目采用 Apache License 2.0。打包时随附依赖与 OCR 模型的授权声明。[许可证](LICENSE) · [俄文模型来源](desktop_core/ocr_models/NOTICE.md)
