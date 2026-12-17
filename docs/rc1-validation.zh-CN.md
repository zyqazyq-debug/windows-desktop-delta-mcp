# Windows Desktop Delta 0.3.0rc1 验收记录

这份报告对应本地 Windows x64 候选包。使用合成订单、导出文档和程序生成的文字样本，不连接实际业务系统。没有在日常工作电脑上启动交互窗口、采集桌面或发送输入。2026 年 12 月 13 日按北京时间整理。

| 核对项 | 结果 |
| --- | --- |
| EXE | `WindowsDesktopDelta.exe`，157,055,944 字节，约 149.8 MiB，无数字签名 |
| SHA-256 | `6ba694d4e564d37684ce99a223cfaa2c4d0b5b88f4c67ac3e98c55977b63580a` |
| 本机源码 | 123 项通过，主动跳过 2 项 Tk 窗口测试，临时用户目录，禁用真实桌面操作 |
| LG 源码 | 125 项通过，含 2 项 Tk 窗口测试。与上一行有重叠，数量不相加 |
| LG 实机环境 | Windows 隔离会话运行真实 EXE 和自建 WPF 进程，使用独立临时配置。交互用户桌面保持锁屏 |
| 语言与布局 | 简、繁、英、俄、法。主窗口 734×632、地图 770×488、任务库 850×505。检查控件分配大小和容器边界，未见越界。未做像素目视验收 |

## 1. 学习、操作与版本

- **重复示教。** 从 WPF 读取真实 UIA 树，测试程序显式提供已知的调用事件。第一次示教产生 0 份草稿，第二次得到 3 份，含两段单步路径和连续路径。连续路径包含输入、查询、关闭已知提示共 3 步，原值被参数 `input1` 取代。读取草稿没有触发动作。验证通过后重启，再次运行只有一次查询和一次关闭。独立观察进程能检测到打包服务的回放信号并恢复采样。此项没有验证真实前台 WinEvent 与鼠标信号的捕获率。
- **入口切换。** 旧布局有一个详情按钮，新版有两个。旧规则遇新版停止，返回原选择条件、订单和账单两个父容器以及进度。脚本缺少业务条件时只建议求助，给出已知的订单父容器后可提出修订。独立验证并登记后，以同一任务名依次打开新版、旧版、陌生版、旧版、新版。4 次已知入口各打开正确详情 1 次。陌生入口返回 `no_match`，触发 0 次。重复请求没有二次点击。没有调用模型。
- **同入口修订。** 从 A 切到 B、再切回 A，修订号按 0、1、2 变化。两次使用过期修订号的写入均被拒绝，使用过期规则的执行没有触发操作。对另一个订单补读返回 `field_identity_mismatch`。5 条历史里 4 条验证通过，1 条为预期拦截。
- **跨版本迁移。** 由真实 a6 EXE 新建临时数据库。候选版首次只读查询保留 v3，首次切换规则升级到 v4，规则回滚后仍是 v4。旧请求在升级前后和回滚重启后共补查 3 次，新增动作 0 次。3 次复用旧编号并改变参数都被拒绝。原始规则和新规则分别可用。旧程序 SHA-256 为 `abfc77c19779ddab90e3757dbc2e386331fd08d20c89a5e66b91bbdf7d77dcfb`。
- **独立 PowerShell 演示。** 由 Windows PowerShell 启动本地临时 WPF 样例和 stdio 服务，验证 5 条路径，再以仅任务模式重启。7 个样例重放，5 个返回预期结果，重号和未知页分别停止。每次重发后核对程序实际收到的事件，额外动作 0 次。临时目录已清理。

## 2. 查询及恢复

[查询测试](../examples/run_query_smoke.py)按实际 WPF 事件核对 20 个场景。前面的步骤已执行时，安全停止不表示外部状态已回到起点。

| 场景 | 判定 |
| --- | --- |
| 首次验证单条、多条、新布局、空结果、已知提示 | 5 条路径独立通过，读取规则可见 5 份完整路径证明 |
| 提前使用尚未验证的多条分支 | 查询已经发出，停在 `branch_not_verified`，没有点击详情 |
| 服务重启后再运行以上 5 条路径，另加一次延迟出现的详情 | 6 次均按实际分支完成。编号、精确小数、整数、日期、勾选和下拉值一致，空结果未返回旧记录 |
| 重号、无匹配编号、预期路径错误 | `ambiguous_row`、`row_missing`、`verification_path_mismatch`，没有点击详情 |
| 两个分支同时满足、陌生页、持续加载 | `ambiguous_branch`、`unknown_branch`、`branch_loading_timeout`，没有继续尝试动作 |
| 详情编号错误 | `value_unconfirmed`，没有把错误记录当作成功结果 |
| 在已收到查询后强制结束私有测试服务，再重启并重发原请求 | `interrupted_run`，查询总计 1 次，不自动补发 |

此外验证了按版本续读表格、拒绝过期版本、密码框不输出、运行参数和指定业务值未出现在测试 SQLite 文件中。单元测试还覆盖行交换和未读页内容变化、分支路径组合、重复请求冲突以及保护容器。此项不证明所有软件的可访问标签都没有敏感信息。

## 3. 服务、读取与成本

- 新配置启动 GUI 为只读。开启操作后，PowerShell 使用真实回环 HTTP 依次验证、单独绑定、验证另一条路径、列任务并查询窗口。仅任务模式下通用端点返回 HTTP 404，未登记任务直接停止。首轮执行、同号重复、只读补取合计只收到一次查询和一次正确详情调用。慢查询时关闭 GUI，收据为 `service_stopped`，没有发出后续点击。
- [双进程竞争](../examples/run_contention_smoke.py)使用两个只开放任务的 stdio 进程，共用临时规则库。两个进程轮换先后，重复两轮。在首个查询仍运行时，同号重试和另一窗口的新请求共 4 次均返回 `busy`，另一窗口提前动作 0 次。首个查询完成后，同号重发返回原收据并可补读字段。两次复用原编号改参数均返回 `request_conflict`。另一窗口在释放后用自己的原编号成功。四个窗口各收到一次查询和一次正确的详情调用。这项互斥以同一 Windows 会话和应用为范围，无法约束其他自动化工具或人工操作。
- WPF 富文本通过 `uia_text_pattern` 读回 36 段合计 1,475 字符，9 次分页拼接后与原文一致。整窗访问 10 个节点，指定子树访问 1 个，未变时返回空增量。测试窗口未收到操作。
- Chrome 使用临时独立配置和可访问性选项。只读 stdio 拒绝全部 8 个操作类工具。合成 H5 页面能在缓存中找到指定按钮，通过 `uia_text_pattern` 读回正文标记。在[异步网页测试](../examples/run_async_web_smoke.py)中，先取得 26 个节点的完整快照。测试端留出 1.2 秒才返回数据，脚本只调用一次 `wait_for_target`，内部采样 6 次，1,325 毫秒后匹配。旧快照不变，增量只有一个修改节点，没有删除。把增量应用到基线后，控件、顺序和主要元数据与同次新快照一致，再读没有变更。
- UTF-8 HTML 与 UTF-16 DCWriter XML 各用一份合成导出文件。每份正文分 5 段读取，混合语言文字、字段和指定表格位置全部匹配，测试中的隐藏内容和元数据标记没有出现在返回中。更换文档后旧文档 ID 被拒绝。

使用 `o200k_base` 对紧凑 UTF-8 JSON 计数。工具定义只保留名称、说明和输入结构。详情比较只统计返回的结构化内容。网页数据只计算每次读取的返回值。各项不含首次定义字段、等待调用、网络传输封装、模型输出和客户端提示词。

| 本轮样本 | 字节 | tokens |
| --- | ---: | ---: |
| 完整操作端 28 个工具 | 32,556 | 8,292 |
| 只读端 21 个工具 | 17,683 | 4,374 |
| 仅任务端 5 个工具 | 2,223 | 511 |
| 合成订单详情整窗 | 3,223 | 1,140 |
| 指定 6 个字段 | 307 | 118 |
| Chrome 合成 H5 整窗 | 5,318 | 1,967 |
| H5 更新一个按钮 | 437 | 173 |
| H5 无变化 | 238 | 98 |

工具定义减少约 93.8%，详情返回减少约 89.6%，H5 单个按钮更新比该页基线减少约 91.2%。这些是本轮样本的差异。真实页面结构、控件 ID、客户端工具加载方式、缓存与分词器都会影响计数。无法据此推算完整业务流程费用。


## 4. 小区域离线 OCR

[离线检查](../examples/check_offline_models.py)逐个比对 EXE 内 5 个 ONNX 模型与本机安装的模型文件。推理使用同一版源码，输入为生成的图卡，模拟截图和焦点，测试时将 Python 的 `socket.socket.connect` 替换为报错函数。它没有启动 EXE 抓取实际屏幕。识别结果拼接后忽略半角空格，因此不能据此判断空格保真度。

| 样本 | 实测 |
| --- | --- |
| 简、繁、英、俄、法各 1 个标签 | 5 个均匹配。使用相同像素再次读取，5 个均命中缓存 |
| 简、繁、英、法共 12 条短语，8 种字号 | 96 / 96 匹配。全屏、密集多行文字及不同缩放条件未覆盖 |
| 俄语 4 条短语、17 种字号、两款字体 | 首次 129 / 136 匹配。只对 7 个疑点复查，最终 135 / 136 匹配。纯黑、纯白两张卡均未触发复查 |
| 保留的失败样本 | Segoe UI 64 像素，预期 `Сохранить файл`，实际只读出 `Сохранить`。词条带 `review=possible_partial_label` |

[配对测量](../examples/benchmark_label_ocr.py)另取 12 张小标签，字号 18、30、46 像素，预热两个识别器后对同一张图交替先后顺序。两组都匹配 12 / 12，通用设置中位数 852.3 毫秒，小区域设置中位数 51.0 毫秒。每个配置每张图测一次，未使用帧缓存。此数据只包含 `detect` 调用，不包含截图、首次加载、图卡生成和 MCP 传输。主机负载会影响结果。

## 5. 验收边界

- 在隔离会话中，原生 Win32 `RICHEDIT50W` 验收未通过。窗口和子控件均报告不可见，UIA 返回 7 个外壳节点，Win32 返回 `window_unavailable_or_modal`。没有改变窗口检查或强行激活。WPF 的通过结果仅适用于 WPF 样例。
- Edge 验收未通过。合成页在读取时先后遇到 UIA 错误和目标消失。不启动 MCP 的对照试验中，使用独立临时配置的应用窗口和普通窗口也会在数秒后退出，退出码 `0x80000003`。现有证据无法确定原因。Chrome 的通过结果不能外推到 Edge、Codex 或所有网页。
- 订单提示为 WPF 窗口内的提示。当前版本没有在解锁的交互桌面重跑真实鼠标与键盘、前台事件录制、物理像素、原生「另存为」对话框、覆盖或落盘测试。早期验收报告对应各自版本。
- 实测使用本机回环 HTTP、stdio 和合成数据。没有连接真实业务系统、读取其他进程内存、使用临床资料或调用 AI。没有覆盖所有 Windows 版本、权限级别和第三方应用。候选包仅供本地试用。


## 6. 复核方式

[本次数据摘要](rc1-evidence.json)保留分支、收据状态、窗口事件计数、模型散列和每组检测耗时。省略临时路径、运行时窗口编号和用户配置，没有附加原始窗口树。使用[操作指南](workflows.zh-CN.md)中的 PowerShell 演示可独立验证打包程序。演示会显示测试窗口，请使用空闲测试会话。

以下命令供开发者使用。在源码根目录按 [构建说明](../README.md)准备 Windows x64 环境，`$exe` 改成实际待验收程序的路径。默认的源码测试会跳过两个 GUI 用例。OCR 检查还依赖 `ocr`、`build` 两组依赖和 Windows 示例字体。

```powershell
$py = '.\.venv\Scripts\python.exe'
$exe = '.\dist\v0.3.0rc1\WindowsDesktopDelta.exe'
& $py -m examples.run_guarded_tests
& $py -m examples.check_offline_models --exe $exe --sweep --output ocr.json
& $py -m examples.benchmark_label_ocr --exe $exe --output paired.json
```

后面的示例会启动真实窗口。使用独立测试会话和本机 .NET Framework 4.x 的 C# 编译器。`run_task_server_smoke` 启动本地 HTTP 服务，`run_async_web_smoke` 启动只返回两项合成内容的临时本机服务。`--samples` 用于保存测试数据，请勿把真实业务窗口作为测试对象。`measure_task_payloads` 需要 `benchmark` 依赖和 `o200k_base` 分词表，首次可能下载分词表。

```powershell
& $py -m examples.run_guarded_tests --gui
& $py -m examples.run_query_smoke --exe $exe --output query.json
& $py -m examples.run_contention_smoke --exe $exe --output contention.json
& $py -m examples.run_layout_task_smoke --exe $exe --output layout.json
& $py -m examples.run_maintenance_smoke --exe $exe --output history.json
& $py -m examples.run_learning_smoke --exe $exe --output learning.json
& $py -m examples.run_wpf_read_smoke --exe $exe --output rich-wpf.json
& $py -m examples.run_export_smoke --exe $exe --output exports.json
& $py -m examples.run_task_server_smoke --exe $exe --output http.json --samples samples.json
& $py -m examples.measure_task_payloads samples.json --output tokens.json
& $py -m examples.run_mcp_read_smoke --exe $exe --web-only --browser 'C:\Program Files\Google\Chrome\Application\chrome.exe' --output web.json
& $py -m examples.run_async_web_smoke --exe $exe --browser 'C:\Program Files\Google\Chrome\Application\chrome.exe' --output delayed.json --samples delayed-samples.json
& $py -m examples.measure_task_payloads delayed-samples.json --output delayed-tokens.json
```

[跨版本脚本](../examples/run_migration_smoke.py)还需要通过 `--previous` 传入 a6 程序，旧程序不在候选包内。原生 RichEdit 测试直接使用 `& $py -m examples.run_mcp_read_smoke --exe $exe`，不传 `--web-only`。
