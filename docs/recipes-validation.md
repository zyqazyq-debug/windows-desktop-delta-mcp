# 配方的 Windows 验收

2026-12-09，本地预览版 `0.3.0a2` 在 Windows 10 x64、构建 19044 上验收。测试在临时用户数据目录内启动独立 WinForms 编辑器，使用真实 ToolStrip 和系统「另存为」对话框，文件内容是固定的测试文本。测试程序分别统计打开对话框、接受保存和点击同名按钮的次数。

| 验收项目 | 单文件 GUI / HTTP | 同一 EXE / stdio |
| --- | --- | --- |
| 首次实际验证 | 3 步通过，文件散列匹配 | 3 步通过，文件散列匹配 |
| 重启编辑器和 MCP，再换文件名 | PowerShell 5.1 执行并查询成功，保存 1 次 | MCP 脚本执行成功，保存 1 次 |
| 页面有 2 个同名按钮 | 返回 2 个候选，点击 0 次 | 返回 2 个候选，点击 0 次 |
| 延迟落盘，关服务再用原请求复核 | 保存 1 次，重启后核实文件 | 保存 1 次，重启后核实文件 |
| 已存在相同结果，再发新任务 | 返回 `already_satisfied`，未再次打开弹窗 | 同左 |
| 只读接入 | 15 项，两个配方操作均被拒绝 | 15 项，两个配方操作均被拒绝 |

两种接入的操作端点均提供 20 个工具。测试检查 SQLite 的逻辑内容，未发现测试文件名、临时目录名或预期文件散列原值。测试全程调用模型 0 次。36 项单元测试通过，包含请求冲突、并发、提交中断、异步页面结构、鼠标移动后命中不同控件时拦住点击，以及五种语言的配方浏览器。每次验收新建临时 EXE 路径，所以不同验收报告可有不同的应用和配方编号。

单文件 `WindowsDesktopDelta.exe` 大小为 156,957,698 字节，SHA-256 为 `a305376776cb47c8560dde9a2c8ff603514afe4e96d373bcd71b1019366dabbd`。传 `--output 报告.json` 可同时记录验收结果和实际测试的 EXE 散列。

同一 EXE 还通过页面地图和原有另存为操作的回归验收。菜单与工具栏分别打开对话框，重启后地图恢复 2 页，对话框编号仍为 `1c75d76f97b070314f120a58`，保留 `MenuBar` 和 `ToolBar` 两条入口。原有逐步操作脚本也完成了文件名回读、原生覆盖确认和输出文件校验。

## 观察、执行和结果核对

1. 脚本先通过 UI Automation 读取工具栏，从真实控件打开对话框，再由 Win32 读取文件名和保存按钮的编号。编写配方时只保存页面、控件条件、参数名和结果条件。
2. `verify_recipe` 实际执行三个步骤。这个 ToolStrip 的 UIA `Invoke` 有时会阻塞到弹窗关闭，连带阻塞辅助功能对象的释放。验收配方为这一个按钮显式选择 `foreground_click`。服务重新读取唯一的 UIA 控件并检查前台和命中位置，在鼠标移动后再次确认命中的控件，然后点击。接下来独立检查新窗口归属和页面结构，再通过原生控件填写、回读和保存。收到控件调用返回本身不足以证明文件已写好。
3. 退出编辑器和 MCP，重新启动同一程序，用新窗口和新文件名执行已保存配方。随后向同名按钮发起一次候选验证，由独立的点击计数核实是否误选。
4. 第三个编辑器在接受保存后延迟落盘。文件尚未出现时重查一次，然后退出服务、放行文件写入、重启服务，再使用同一个 UUID 和参数查询。计数文件由编辑器写入，测试同时核对输出文件的 SHA-256。

## 在本地复现

从仓库目录运行以下命令。测试会临时启动自己的窗口并要求该窗口保持可见，关闭后临时目录随测试清理。GUI/HTTP 用例另外通过 Windows PowerShell 5.1 调用同一 EXE 上的操作地址和只读地址。

```powershell
$python = '.\.venv\Scripts\python.exe'
$exe = 'dist\v0.3.0a2\WindowsDesktopDelta.exe'
& $python -m unittest discover -s tests -q
& $python -m examples.run_recipe_smoke --exe $exe --transport http
& $python -m examples.run_recipe_smoke --exe $exe --transport stdio
& $python -m examples.run_page_map_smoke --exe $exe --transport http
& $python -m examples.run_mcp_save_smoke --exe $exe
```

## 上层脚本如何处理结果

从 `0.3.0a4` 起，`verify_recipe`、`run_recipe` 和 `read_recipes(request_id=…)` 的返回值带有 `next_action`。它由当前请求的收据派生，脚本读取历史请求时也可获得。只读查询本身仅返回库中已记录的进度。

2026-12-10 的验证通过了 62 项无界面测试，并在打包后的 EXE 上用 stdio 检查了 9 项结果。后者使用独立的临时配置和合成请求记录，查询前后数据库散列相同，桌面操作次数为零。LG 上的窗口操作验收对应 `0.3.0a3`。

| `next_action` | 脚本处理方式 |
| --- | --- |
| `done` | 结束。保留原状态，以区分本次已核验的步骤与动手前已经满足的目标。 |
| `stop` | 调用方已经选择停止，保留原文件并结束。 |
| `retry_same_request` | 应用正忙。在任务期限内退避，向同一个服务重新提交原工具、原 UUID 和原参数。首次请求可能尚未取得执行权。 |
| `read_status` | 通过只读工具按 UUID 查进度，设置轮询期限。 |
| `recheck_file_same_request` | 已登记的请求允许复核迟到的文件。在同一份本地库上用原工具、原 UUID、原参数重查，服务核对文件结果。 |
| `request_user_policy` | 重名文件需要业务决定。询问使用者或读取已明确配置的策略。若决定变更参数，先核实之前的请求状态，再作为新的业务意图提交。 |
| `review_recipe` | 查找正确配方或检查缺少验证的入口。变更的规则先在合成数据上实测；`verify_recipe` 会产生真实操作。 |
| `review_evidence` | 结束自动推进，核对原意图、已完成步骤和局部证据。包括未知请求、请求冲突、仅看见结果但无法确认派发，以及无法分类的旧记录。 |

`phase` 描述当前步骤。`not_dispatched` 仍可能出现在已经完成其他步骤的请求里。遇到控件歧义时，先看失败步、匹配数量和父容器；若需要模型协助，可只传这一处的证据。

下面的 PowerShell 示例重放已验证配方。调用方提供并保存 `$requestId`、`$recipeId` 和 `$parameters`。脚本只对三个可以自动继续的结果轮询；轮询期限到达后，调用方保留原请求供后续核查。

```powershell
$client = '.\examples\Invoke-DesktopRecipe.ps1'
$run = @{ RequestId = $requestId; RecipeId = $recipeId; ProcessId = $processId
          WindowHandle = $hwnd; Parameters = $parameters }
$deadline = [DateTime]::UtcNow.AddSeconds(15)
$receipt = & $client @run
$automatic = @('read_status', 'retry_same_request', 'recheck_file_same_request')
while ($receipt.next_action -in $automatic -and [DateTime]::UtcNow -lt $deadline) {
    Start-Sleep -Milliseconds 300
    if ([DateTime]::UtcNow -ge $deadline) { break }
    if ($receipt.next_action -eq 'read_status') {
        $receipt = & $client -RequestId $requestId -Status
    } else {
        $receipt = & $client @run
    }
}
$receipt | Select-Object status, reason, step, next_action
```

`read_recipes(request_id=…)` 可在只读连接查询上次记录的状态。若服务恰在登记提交意图后崩溃，最终文件匹配也只能记录为 `result_observed`，该次候选不会入库。这个崩溃条件通过故障注入测试覆盖。

页面地图可自动记录入口和页面关系。本版的可执行步骤及预期结果由脚本或使用者定义，适用于能暴露对应 UIA 或 Win32 控件的程序。每个应用仍需验证自身的成功条件。
