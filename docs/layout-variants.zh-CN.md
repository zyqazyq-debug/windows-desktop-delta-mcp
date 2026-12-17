# 按当前布局选择已验证配方

`0.3.0a6` 允许同一个任务在不同入口布局上各自保留一条已验证配方。任务名由调用方确定，例如 `orders.open_details`。MCP 按应用标识、任务名、读取方式和入口页的结构编号，在本机 SQLite 库中精确查找。应用或服务重启后可继续使用，窗口句柄和进程编号使用本次启动的值。

## 一次登记，按布局使用

1. 在目标布局调用 `verify_recipe`，让规则实际执行并核验结果。保留这次验证的请求 UUID。已有成功验证收据也可用于登记。
2. 在操作端调用 `bind_recipe_variant(task_key="orders.open_details", verification_request_id=…)`。服务从收据确定这次真正验证过的入口页。对另一布局分别验证、登记；两条配方各自保留编号。同一条关联可以重复登记，同一任务和布局试图换绑另一配方会得到 `binding_conflict`。首次登记成功时，配方库升级到版本 3。
3. 重放时先调用只读工具 `select_recipe_variant(task_key=…, hwnd=…, pid=…, provider="uia")`。匹配时，将返回的 `recipe_id`、`task_key` 和 `page_id` 分别作为 `run_recipe` 的 `recipe_id`、`variant_task_key` 和 `variant_page_id` 传入。开始执行前服务再次核对实际布局。未登记的入口返回 `no_match`，脚本可停止并报告当前页。

若需要核对已有绑定，按配方编号调用 `read_recipes(recipe_id=…)`，查看返回的 `variants`。默认库位于 `%LOCALAPPDATA%\Windows Desktop Delta\recipes.sqlite3`。绑定按入口布局区分；两套程序若入口结构相同、差异只在后续弹窗中出现，需要在相应步骤核验该弹窗。

## PowerShell

调用方持久保存每次业务任务的 `$requestId`，提供当前进程、窗口及配方参数。脚本会在首次提交时选择布局。相同任务断线重试时，脚本读取原请求绑定的规则，再带原参数查询执行结果。

```powershell
.\examples\Invoke-DesktopRecipe.ps1 -RequestId $requestId -TaskKey 'orders.open_details' `
    -ProcessId $processId -WindowHandle $hwnd -Parameters @{ number = $expectedOrder }
```

## LG 合成程序复现

2026-12-10 在 LG Gram（Windows 11，构建 22631）上，旧版通用「详情」规则和新版限定订单组的「详情」规则分别验证一次，均以 `orders.open_details` 登记。本地测试库完整性检查通过，并保留了两个不同的配方编号。

随后用独立的 Python 进程启动重放，每轮都关闭并重开订单程序和 MCP 服务。旧 → 新 → 旧 → 新共四轮均选对规则，每轮点击订单按钮一次、发票按钮零次，四次分别读回本轮的不同订单号。重放期间模型调用、重新验证和重新登记次数均为零。切到未登记的第三种布局时返回 `no_match`，两个按钮点击数均为零。

同一个旧请求在新版界面重查时只返回既有收据。另起新请求却传入旧版的布局选择时，执行端返回 `page_changed` 并记录预期页和当前页；两种情况下均未点击。

在已解锁的专用 Windows 测试会话中运行。两个命令分别启动新的 Python 进程。`--state-dir` 要指向同一目录，测试用的应用路径、独立配置和配方库保存在其中。`--candidate-selector` 指向经过复核的新版选择条件；示例使用订单组内的「详情」。仅在学习阶段需要提供它。

```powershell
py -3 examples/run_layout_variants_smoke.py --phase learn --exe $exe --state-dir $stateDir --candidate-selector $candidate --output learn.json
py -3 examples/run_layout_variants_smoke.py --phase replay --exe $exe --state-dir $stateDir --output replay.json
```
