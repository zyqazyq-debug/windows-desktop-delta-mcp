# 页面地图跨重启验收

2026-12-08，在 Windows 10 x64（构建 19044）上测试独立项目的本地预览版 `0.3.0a1`。同一个单文件 EXE 分别通过 GUI 的只读 Streamable HTTP 地址和只读 stdio 接受 MCP 查询。

## 同一页保留两个入口

测试程序是独立编译的 WinForms 编辑器。它提供真实的 Windows 菜单、ToolStrip 工具栏和系统另存为对话框。脚本点击这两个入口并取消对话框。测试程序没有向记录器发送入口名称或模拟辅助功能通知。

| 操作 | GUI / HTTP | stdio |
| --- | --- | --- |
| 第一次从「文件 → Save As」进入 | 记录菜单项 `Save As` | 记录菜单项 `Save As` |
| 完全退出编辑器和 MCP 后重开 | 自动恢复 2 页，启动 GUI 时省略 PID | 用新 PID 选中程序，恢复 2 页 |
| 换文件名，通过工具栏按钮打开 | 原对话框累计 2 次，保留 2 条入口 | 原对话框累计 2 次，保留 2 条入口 |
| 保持记录器运行，再次退出并重启编辑器 | 自动接续第三个进程 | 自动接续第三个进程 |
| 查存档中的测试文件名、临时目录和 EXE 路径 | 查询均无匹配 | 查询均无匹配 |

两种接入都只产生编辑器主页和文件对话框两个页面。文件对话框的 `page_id` 均为 `1c75d76f97b070314f120a58`。菜单路径的依据是 Windows 的菜单状态和选中的命令，工具栏路径的依据是鼠标在已识别按钮上按下，随后出现属于同一窗口的对话框。两条路径的 `via.container` 分别为 `MenuBar` 和 `ToolBar`。建图、恢复和验证都没有调用大语言模型。

另一个脚本通过同一 EXE 在独立的临时目录内更改文件名、核对输入框回读、处理原生覆盖确认，最后比对输出文件的 SHA-256。该次运行的控件页基线为 838 个 UTF-8 字节，未变化的差量为 216 字节，文件名变化的差量为 396 字节。这些数字只计该次控件页的有效载荷。

25 项单元测试通过。与存储有关的用例覆盖并发写入、不同应用隔离、跨会话不串接路径、同一控件的多种证据合并、停止后保留地图，以及损坏或新版本数据库的处理。

## 复现

在独立仓库的 Windows 虚拟环境中运行。跨重启测试会用系统的 .NET Framework C# 编译器创建临时编辑器。测试期间请让测试窗口保持可见。以下命令使用本地预览包。

```powershell
.\.venv\Scripts\python.exe -m examples.run_page_map_smoke --exe .\dist\v0.3.0a1\WindowsDesktopDelta.exe --transport http
.\.venv\Scripts\python.exe -m examples.run_page_map_smoke --exe .\dist\v0.3.0a1\WindowsDesktopDelta.exe --transport stdio
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --exe .\dist\v0.3.0a1\WindowsDesktopDelta.exe
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

受测 EXE 的 SHA-256 为 `9ffe8983d5378864bd568f5c4b43314652cba276429f1b939beb8ca7001a0bd9`。此次覆盖一个受控 WinForms 应用及系统文件对话框。其他应用的工具栏可能提供不同的可访问性事件。只有窗口先后关系可证实时，地图会记录 `window_sequence`。
