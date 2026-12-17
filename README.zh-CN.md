# Windows Desktop Delta MCP

**选定软件，让 Delta 学习重复路径。每种布局验证通过后，脚本就能直接执行，无需再调用 AI。** [English](README.md)

[下载 0.4 预览版 · Windows x64 单文件](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/WindowsDesktopDelta.exe) · [版本说明和校验值](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/tag/v0.4.0a5) · [42 秒中文演示 MP4](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/DesktopDelta-0.4-zh.mp4) · [稳定版 0.2](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/tag/v0.2.0)

[![在模拟订单软件里学习订单列表、详情和物流页之间的路径。换一笔订单后脚本重放，遇到陌生布局停下。](docs/parcel-demo-zh.gif)](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/DesktopDelta-0.4-zh.mp4)

打开「页面地图」，选择允许学习的软件。你正常操作时，Delta 观察当前位于前台的已选软件，分别在本地保存页面和入口。重复路径可以生成**待复核的草稿**。核对目标、用安全的测试数据实际验证、登记为任务之后，脚本就能自行执行。遇到没见过的界面，再交给人或 AI 判断。

[演示中的订单程序](docs/preview-0.4.md)走了两遍「订单列表 → 订单详情 → 查看物流」，得到了两步导航草稿。验证后重启服务，换一笔订单，**脚本完成 2/2 步，模型调用 0 次**。用同一请求重试，新增点击 **0 次**。新版布局里出现两个同名按钮，返回 `no_match`，点击 **0 次**。学习输入来自模拟操作，验证与重放由发布版 EXE 通过 MCP 实际执行。[原始结果](docs/parcel-demo.json) · [复现实验](examples/run_parcel_demo.py)

也可以只用 Delta 读取 Win32 和 UI Automation 控件、按基线获取变化、对局部截图做离线 OCR。部分被遮挡的窗口可以通过控件直接操作，应用自身仍可能激活窗口。[遮挡实测](docs/preview-0.4.md#covered-windows) · [软件、脚本和 AI 的分工](docs/rules.zh-CN.md)

## 先在本机试用

双击 `WindowsDesktopDelta.exe` 即可打开控制窗口，运行时和 OCR 模型都在 EXE 里。新用户首次启动默认为只读，学习名单为空。想先看脚本如何选择分支，可以在 PowerShell 运行下面的离线预演。它不会打开业务窗口或发出桌面动作。

```powershell
.\WindowsDesktopDelta.exe --preview --demo --case multi --steps | ConvertFrom-Json
```

[更多预演](examples/preview_recipe.md) · [从示教到脚本运行](docs/workflows.zh-CN.md) · [多软件实测与限制](docs/multi-app-validation.zh-CN.md) · [入口核对](docs/entry-checks.zh-CN.md) · [交互地图](docs/learning-atlas.zh-CN.html) · [六阶段补测](docs/learning-study.zh-CN.md)

### 配对本机 Codex

1. 把 EXE 放在固定目录。若已打开，请先关闭，再运行 `.\WindowsDesktopDelta.exe --paired`。配对后，所有 GUI 服务路径都要求认证，同一 Windows 用户下次启动也会沿用配对。
2. 点 **复制 Codex 配置**，在当前用户的 `~/.codex/config.toml` 添加一次。已有 `[mcp_servers.windows-desktop-delta]` 时更新原段，避免重复添加。[本机认证辅助命令](https://developers.openai.com/codex/mcp)通过管道提供认证信息。请勿将命令输出粘贴到对话中或保存为记忆。
3. 新开 Codex 会话。默认通过 Streamable HTTP 连接 `http://127.0.0.1:17867/active/mcp`，同一个地址随 GUI 权限切换。初始化时服务会按当前模式提供操作指引，无需额外写入全局记忆。客户端若缓存了工具列表，切换模式后请重新连接。

密钥由 Windows 当前用户保护，保存在 `%LOCALAPPDATA%\Windows Desktop Delta\http-pair.bin`。以同一用户身份运行的程序也能请求认证信息，请只接入可信的客户端。移动 EXE 或更换端口后，需要更新原配置。

### 用 GUI 控制权限

| 选择 | 专用路径 | 工具数 | 用途 |
| --- | --- | ---: | --- |
| 只读 | `/read-only/mcp` | 22 | 查看窗口、地图、规则和诊断 |
| 仅运行已绑定任务 | `/tasks/mcp` | 5 | 查任务、找目标窗口、执行已绑定任务、复查状态与结果 |
| 允许桌面操作 | `/mcp` | 29 | 点击、输入、验证草稿、登记与切换规则。此模式也开放另两个专用路径 |

点 **停止服务**，等服务停稳，切换权限或修改端口，再启动。最小化可继续运行，关闭窗口会停止这份 HTTP 服务。已经发出的动作无法通过停止服务撤销。想停掉本地学习，请在「页面地图」里另行暂停。仅任务模式仍能发出已登记的动作。

![已配对的中文 GUI 在临时演示端口运行，示例开启了桌面操作](docs/gui-zh-CN.png)

### 其他客户端

新用户直接双击启动且尚未配对时，GUI 提供 HTTP 接入提示词和客户端命令。默认只读地址为 `http://127.0.0.1:17867/read-only/mcp`。未配对时，同机其他进程也能访问已开启的工具，请勿转发端口。按当前模式选择专用路径，切换模式后更新地址。每个客户端只需配置一种连接方式。

使用 stdio 时，客户端会另启一份进程。**GUI 的停止按钮和权限选择只控制这份 GUI 提供的 HTTP 服务**。stdio 只读使用 `--mcp --read-only`，仅运行已绑定任务使用 `--mcp --tasks-only`。只传 `--mcp` 会开放桌面操作。

### 操作前核对环境

只读或完整模式先调用 `desktop_overview(context_only=true)`，遇到 `unavailable` 就停止。可用时仍须核对目标窗口。异步页面将 `inspect_window` 返回的 `version` 作为 `wait_for_control_change` 的 `since_version`，同时提供唯一的 `ready_text` 和 `settle_ms`。启用稳定等待后，只在 `settled=true` 时使用变化，并另外核对业务结果。[运行环境与异步页面](docs/settled-reads.zh-CN.md)

仅任务模式先用 `list_tasks` 和 `task_windows` 核对目标。超时后先查 `read_task_status`。同一操作重试时沿用原请求 UUID 和参数。普通点击、输入没有请求编号去重，结果不明时请先核实。

## 语言与 OCR

界面和接入提示词支持简体中文、繁體中文、English、Русский 和 Français。首次使用跟随 Windows 显示语言。右上角可以立即切换，程序会记住选择。切换语言期间，已连接客户端可以继续使用服务。

控件返回应用实际显示的文字。自绘区域调用 `capture_region` 时，`language` 可以取 `zh-CN`、`zh-TW`、`en`、`ru` 或 `fr`，默认 `auto` 跟随启动器语言。识别俄文用随 EXE 提供的东斯拉夫语模型。即使界面使用中文，也能指定 `language="ru"` 读取俄语应用。OCR 的准确度受字号、清晰度和应用绘制方式影响。

小标签按区域大小调整检测尺寸。`ocr_reused=true` 表示相同窗口、区域、像素和语言命中近期结果。词条带 `review=possible_partial_label` 时可能漏字，请核对原图或相关控件，不要据此自动点击。

## 读取网页、富文本和导出文档

1. 用 `desktop_overview` 选定窗口。调用 `inspect_window(hwnd=…, pid=…, limit=1)` 即可取得 `observation_id`。即使首次只返回一条，仍可查找整棵已采集的窗口树。
2. 调用 `find_controls(observation_id=…, role="Document")` 找正文节点，或用 `query` 搜控件文字。传 `root_id` 只搜指定子树。查找在已有快照中完成，保持窗口焦点与滚动位置。
3. 对目标节点调用 `read_element_text(observation_id=…, element_id=…, limit=1500)`。下一段带回 `text_id` 和 `next_offset`，即可续读同一份文本。返回值注明来源，包括 UIA 文本接口、原生 RichEdit 或已观察到的文档子树文字。实时 H5 读取范围取决于应用向 Windows 暴露的内容。

首次通过 UIA 观察 Chromium 窗口时，如果只见外壳或空文档，MCP 等 350 毫秒再采样一次。已有内容立即返回。例如工具栏已经出现、正文还在加载，上层可以调用 `wait_for_target(hwnd=…, pid=…, role="Text", query="审核完成", exact=true)`。首次只返回一条控件也能等到后面的目标。输入框可按可访问名称 `name`、精确值 `expected_value` 和启用状态 `enabled` 匹配。单次 Windows 接口调用可能超过设定的轮询期限。

找到目标容器后，调用 `inspect_window(hwnd=…, pid=…, observation_id=…, live_root_id=…)`，就只实时枚举该分支。随后可带版本取局部变化，也可给 `wait_for_target` 传 `observation_id` 和 `root_id`，避免同名的旁支控件误触发。复用已有快照翻页时枚举次数为零。加 `include_metrics=true` 可看访问节点数与枚举耗时。分支消失时重新读取窗口。执行控件动作前使用整窗观察编号。

要读导出的 HTML 或 DCWriter XML，可在启动器里选择一份本地文件（最大 16 MiB）。先调 `read_export()` 取得 `document_id`，再按章节、文字块、字段或表格单元格取数。例如 `kind="cell", table=1, row=2, column=1` 读取第一张表第二行第一格。分页使用返回的 `next`。切换文件后，旧编号失效。MCP 客户端通过编号读取已选文件。

## 在使用多个软件时自动学习

1. 点 **页面地图**，选择正在运行的程序并点 **添加软件**。按需添加其他程序。默认名单为空，只有本地用户可以修改名单。
2. 最小化启动器并照常工作。只观察名单中启用且位于前台的软件。切换软件、暂停或运行已识别的配方时会切断当前路径。浏览另一张地图不会更改正在学习的软件。
3. 选中某行查看页面、观察次数和入口。展开页面看控件和来路。多入口可能是两个按钮通往同一页，也可能是结构相同的不同业务页。计数标签相似的页面可互相对照。程序保留原始编号和已验证规则。
4. 可以单独暂停、全部暂停或移出名单。重启沿用设置。恢复全部时，单独暂停的软件仍保持暂停。移出名单保留文件，清除地图需要先暂停并确认。停止 HTTP 服务后，学习仍可继续。

每份地图独立保存在 `%LOCALAPPDATA%\Windows Desktop Delta\maps\`。名单记录程序文件名和应用标识，标识取自 Windows 应用 ID 或规范化的 EXE 路径。共用宿主的不同应用可能共用地图，移动普通 EXE 可能产生新地图。学习过程不截屏，不把输入框的值、文档正文写入地图。控件标签和自动化标识仍可能含敏感信息。

脚本或 AI 先调 `list_page_maps()`，按 `app_id` 选软件，再调 `read_page_map(app_id=…, map_id=…, review=true)`。需要按钮标签时加 `include_labels=true`，看详情时传 `page_id`。重复路径可通过 `read_workflow_candidates(app_id=…, map_id=…)` 查看。`map_id` 用于本次连接期间核对地图，重启后重新获取。stdio 以 `--map-pid 1234 --map-pid 5678` 指定本次学习名单，PID 请换成实际值。

### 用脚本复用已验证的流程

在 **任务库 → 学习草稿** 中检查候选路径。候选规则只描述观察到的操作，需核对目标与结果条件。使用 `verify_recipe` 实际验证，再用 `bind_recipe_variant` 登记为任务。每个入口布局、每条结果路径都要独立验证。下次打开软件，脚本传任务名即可选取对应规则，遇到未知布局会停止。[登记、重放与早期验收](docs/layout-variants.zh-CN.md)

例如，订单查询可能直接出现详情、返回多行、提示无结果，或先显示加载页。脚本可以按订单号精确选行、在同名按钮中限定父容器，并用详情页编号复核。`read_fields` 按声明返回所需字段，表格续页会检查内容和顺序。实际数据只返回给调用方。需要复核时，脚本可先按原因分类，再把无法解释的选择条件和父容器交给上层。[查询示例](examples/run_query_smoke.py) · [异常分类](examples/triage_recipe_evidence.py)

页面地图支持入口分支。配方可为同一目标页指定工具栏、菜单和尝试顺序。示教后，用 `verify_recipe` 在要使用的各个布局中实际验证相应入口。`read_recipes(recipe_id=…)` 的 `verified_routes` 列出通过的步骤、来源页和入口。运行时根据实时控件和菜单状态选择。命令可能已发出时，程序只观察结果。原生「另存为」配方还可显式声明重名策略。[分支用法和实测](docs/branch-validation.md)

预览版已验证 GUI 和 stdio 两种接入，中途重启应用和记录器后仍保留两个入口。[验收记录与复现命令](docs/page-map-validation.md)

程序或使用者可以根据页面地图编写配方。调 `recipe_context(hwnd, pid)` 取得应用、页面和控件选择条件。`uia` 视图和页面地图共用页面编号，原生文件对话框可以用 `provider="win32"` 读取数字控件编号。每一步使用配方指定的视图重新识别页面。

1. 给每一步指定目标和成功条件。例如点击工具栏的「另存为」，等到属于原窗口的新对话框，填入并回读文件名，最后点击保存并核对文件 SHA-256。如果某个工具栏的 UIA 调用会阻塞到弹窗关闭，可在该步声明 `method="foreground_click"`。执行时根据实时控件位置点击，并确认鼠标下仍是同一控件。配方不保存坐标。
2. 在操作端点调用 `verify_recipe` 会**实际执行**候选流程。全部通过后，程序才把配方写进本地库并返回 `recipe_id`。启动器的「任务库 → 已验证」可展开查看步骤和复制编号，脚本也可用 `read_recipes(app_id=…)` 查询。
3. 下次打开相同程序，用当前 PID、窗口句柄、同一个配方编号和本次参数调用 `run_recipe`。一次任务使用一个请求 UUID。超时或断线后，带同一个 UUID 和参数重查，服务可以复核迟到的文件。如果要开始另一项任务，再生成新 UUID。

PowerShell 可直接对接启动器的默认端口。下例的参数名对应「另存为」配方。把请求编号随任务保存，`$outputPath` 和 `$expectedSha256` 由调用方提供。

配对模式下，每条脚本命令都需加 `-PairedExe $exe`，其中 `$exe` 指向可信的本机程序。[配对脚本示例](docs/preview-0.4.md#local-scripts-with-pairing)

```powershell
$requestId = [guid]::NewGuid()
$job = @{ output = $outputPath; hash = $expectedSha256 }
.\examples\Invoke-DesktopRecipe.ps1 -RequestId $requestId -RecipeId $recipeId -ProcessId $processId -WindowHandle $hwnd -Parameters $job
.\examples\Invoke-DesktopRecipe.ps1 -RequestId $requestId -Status
```

配方和执行记录保存在 `%LOCALAPPDATA%\Windows Desktop Delta\recipes.sqlite3`。运行参数的原值不入库，应用自行提供的控件名称可能含业务文字。配方运行结果及按请求编号查询的记录都提供 `next_action`，脚本可据此退避、查进度、复核文件或询问使用者。正常执行不调用模型。[状态与处理方式](docs/recipes-validation.md#上层脚本如何处理结果) · [PowerShell 客户端](examples/Invoke-DesktopRecipe.ps1)

Win32、Chrome H5、RichEdit 和自绘 OCR 的耗时、返回字节数及 token 数可用[四场景基准脚本](examples/benchmark_reading.py)测量。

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

从仓库目录执行。不需要 OCR 时可用 `pip install .`。使用只读 stdio 的宿主可将 Python 绝对路径设为命令，参数设为 `["-m", "desktop_core.mcp_server", "--read-only"]`，也可直接调用 EXE 并传 `["--mcp", "--read-only"]`。`--mcp --tasks-only` 只开放任务工具。旧的 `--mcp` 调用保留操作能力。GUI 和 stdio 启动时均可用 `--document 路径` 选定一份导出文件。

```powershell
.\.venv\Scripts\python.exe -m examples.run_guarded_tests
```

可用 `--private-gui` 在独立且不切换到前台的测试桌面上跑完整回归。上述回归使用临时设置目录，默认跳过 Tk 窗口。其余示例会启动测试窗口。需要验证界面时，在专用的 Windows 测试会话中给上述命令加 `--gui`。下列 HTTP 示例使用未配对端点，会改变前台状态，请使用空闲的测试桌面。

```powershell
.\.venv\Scripts\python.exe -m examples.run_mcp_read_smoke --url http://127.0.0.1:17867/read-only/mcp --browser "C:\Program Files\Google\Chrome\Application\chrome.exe"
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --visual --url http://127.0.0.1:17867/mcp
```

读取验收使用真实 Windows RichEdit 控件；传入 Chrome 或 Edge 路径时，还会在独立浏览器配置中验证合成 H5 页。操作验收使用启用操作的服务，创建自己的测试窗口和临时文件。保持该测试窗口在前台，可验证多语言输入和 OCR、坐标点击、原生另存为、覆盖确认与最终文件散列。去掉 `--url` 可测试源码的 stdio 入口。[构建说明与工具清单](README.md)

本项目采用 Apache License 2.0。打包时随附依赖与 OCR 模型的授权声明。[许可证](LICENSE) · [俄文模型来源](desktop_core/ocr_models/NOTICE.md)
