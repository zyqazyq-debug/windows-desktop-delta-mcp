# 用软件地图选择入口

本地预览 `0.3.0a3` 扩展了原有 `verify_recipe`、`run_recipe` 和 `read_recipes`。读取端点可以查看配方和已验证的入口组合。实际试验和运行使用启用了操作的端点。

## 2026-12-10 验收

Windows 10 x64（构建 19044）上的源码和 LG Gram Windows 11（构建 22631）上的单文件 EXE 均通过了下表用例。两次均通过 GUI 的 HTTP MCP 服务操作合成 WinForms 编辑器与原生「另存为」窗口。编辑器分别统计入口命令、打开弹窗、接受保存和实际写盘，测试脚本核对最终文件内容。

| 条件 | 实际入口或分支 | 打开弹窗 / 接受保存 / 落盘 |
| --- | --- | --- |
| 工具栏隐藏 | 已在隐藏布局实际验证的菜单入口 | 1 / 1 / 1 |
| 命令触发后延迟 950 毫秒才打开对话框 | 等待原工具栏动作 | 1 / 1 / 1 |
| 重名并显式允许覆盖 | 核实属于保存窗口的覆盖确认及目标路径 | 1 / 1 / 1 |
| 重名且没有策略，或明确指定停止 | 保留原文件 | 0 / 0 / 0 |
| 文件延迟写出，期间重查并重启服务 | 同一请求复核散列 | 1 / 1 / 1 |

在 LG 上，菜单入口尚未验证时，执行请求返回 `route_not_verified`，三个计数均为零。慢弹窗用例端到端耗时 2.126 秒，编辑器仅收到一次工具栏命令。显式覆盖只出现一个属于该保存对话框的确认窗。延迟落盘时，同一请求复查的计数为 1 / 1 / 0，重启服务后再用原请求编号核对文件，最终为 1 / 1 / 1。

Windows 10 与 LG Gram Windows 11 还分别通过同一单文件 EXE 的 stdio 接口测试了独立的合成订单程序。在两台机器上，菜单和工具栏都指向同一详情页。重开订单程序并隐藏工具栏后，同一配方两次都从菜单进入，分别读回当次选中的 `SYNTHETIC-RUN-D-01` 和 `SYNTHETIC-RUN-D-02`。订单编号未出现在页面地图和配方数据库的逻辑内容中。两种业务场景均未调用 AI。

60 项单元测试通过。受测 EXE 的 SHA-256 为 `5abb975f6a92712a91533638604f042332961a236a825b7c34926499419fa88a`。

## 配置和验证

1. 在页面地图中选择应用。分别通过工具栏和菜单打开目标窗口。若隐藏工具栏会改变页面结构，也在这种布局下演示一次菜单入口。取目标页的 `page_id` 和 `incoming`，确认来源页、容器、命令和观察依据。焦点变化或两个窗口先后出现，只能用作调查线索。
2. 在已有的 `invoke` 步骤添加 `routes`，指定 `source_pages`、`dest_page_id`、`command_name` 和按顺序排列的 `order`，例如 `["toolbar","menu"]`。来源和目标地图页使用 UIA 编号。工具栏需要可点击的可访问按钮及 `foreground_click`。菜单使用当前原生菜单中的唯一同名、同编号且启用的命令。`expect` 仍需验证原窗口实际拥有的新弹窗，可同时指定 Win32 视图。
3. 对不同布局分别使用新的请求编号和测试数据运行 `verify_recipe`。一次完整成功才会记下该配方、步骤、来源页和入口的组合。用 `read_recipes(recipe_id=…)` 查看 `verified_routes`。编写和打开新配方的例子见[文件导出](../examples/run_branch_smoke.py)和[订单详情](../examples/run_details_branch_smoke.py)。
4. 调用 `run_recipe` 时，系统依据本地地图与实时窗口状态选择有验证记录的入口。如果在派发前明确发现入口消失，可尝试剩余入口。命令可能已发出后，即使弹窗迟到也只等待结果。`phase` 表示当前阶段，`route_choices` 记录已发出的路线，`unsent_routes` 记录派发前被排除的尝试。崩溃发生在登记意图与发出命令之间时，同 UUID 重查可能得到 `needs_review`。

## 文件重名

可以在末步 `file_sha256` 下声明 `collision`，包含 `policy_param`、实测 Win32 `confirmation_page_id` 和 `confirm_target`。该分支针对原生文件名输入框和保存按钮。它在保存前重核刚刚回读的完整路径，在确认覆盖前重新核对文件身份和散列，并识别属于保存窗口、包含相应文件名的覆盖提示。Windows 通用对话框使用本机语言资源，另支持已经核实的简中和英文 .NET Framework 覆盖提示。其他提示会返回待核实。

| 调用方传入的策略 | 目标已存在且内容不同 |
| --- | --- |
| 省略策略 | 返回 `file_exists_policy_required`，在打开窗口前停止 |
| `stop` | 返回 `file_exists_stop`，保留原文件 |
| `overwrite` | 检查文件、提示内容和原生确认按钮后执行一次覆盖，再核对结果文件散列 |

已存在且散列相同返回 `already_satisfied`。调用方也可以显式提供另一个输出路径发起新任务。文件延迟落盘时，使用原请求编号和参数重查，同一请求只复核结果。历史配方继续使用原有步骤；新版本首次写入时升级配方库到版本 2，保留既有配方和请求。升级后的库供新版程序使用。

## 复现

在专用测试机已解锁的 Windows 会话中顺序运行，运行期间请将该会话留给测试。工具栏点击和系统弹窗会占用前台焦点。测试使用临时 WinForms 程序、独立配置和合成数据，通过 MCP 调用，全程无需配置模型客户端。测试程序分别统计打开弹窗、接受保存和实际写文件的次数。

```powershell
$python = '.\.venv\Scripts\python.exe'
$exe = 'dist\v0.3.0a3\WindowsDesktopDelta.exe'
& $python -m examples.run_branch_smoke --exe $exe --transport http --output build/branch-a3-http.json
& $python -m examples.run_details_branch_smoke --exe $exe --output build/details-a3.json
```
