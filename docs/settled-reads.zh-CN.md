# 0.4.0a4 · 等待异步页面

表格常在工具栏之后出现。有的程序先显示“已就绪”，随后才填完最后一行。这时脚本可以向 MCP 提交一次等待请求，指定就绪文字和稳定时长。MCP 在本机重复读取同一范围，只把最终变化交给调用方。默认的首个变化模式仍然可用。

## 先确认当前会话

调用 `desktop_overview(context_only=true)` 只检查当前进程所在的 Windows 窗口站。此步骤不枚举应用、不读标题、不抓屏，也不切换桌面。

| 返回 | 脚本处理 |
| --- | --- |
| `station_visible` | 可继续按 PID 查询指定窗口。仍要核对窗口归属、前台与遮挡，不能据此判断已解锁 |
| `unavailable` 且原因为 `noninteractive_window_station` | 当前进程没有可显示窗口的环境。停止尝试桌面操作，在目标用户的交互桌面启动程序 |
| `unavailable` 且原因为 `window_station_unknown` | 无法确认当前窗口站。检查启动环境，不扩大读取范围 |

两种异常都带 `retryable=false`。本地离线规则预演不依赖可见窗口。关于 Windows 窗口站的说明见 [Microsoft 的窗口站文档](https://learn.microsoft.com/en-us/windows/win32/winstation/window-stations)和 [USEROBJECTFLAGS 定义](https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-userobjectflags)。

## 给脚本的最短路径

1. 用 `inspect_window` 取得整窗快照。对有同名标签的界面，先用 `find_controls` 确认唯一面板，再用 `inspect_window` 传入原 `observation_id`，把 `parent_id` 设为面板自己的控件编号。这样就将后续比较限制在面板的直接子项。要只枚举整棵分支，可改用 `live_root_id`。
2. 保留该范围的 `version`。等待由用户操作或已经发出的命令引起的变化。读工具本身不点击或发出命令。
3. 给 `wait_for_control_change` 传入以下参数，将示例版本换成上一步的返回值。文字要和实际界面完全一致。

```json
{
  "since_version": "<version>",
  "timeout_ms": 3800,
  "interval_ms": 250,
  "settle_ms": 200,
  "ready_text": "Ready"
}
```

4. 只在 `status=changed`、`settled=true`、`view.mode=delta` 和 `view.base_version` 等于原始版本时合并变化。按 `removed_ids` 删项，按 `upserted` 更新，再应用可选的 `element_order` 和 `metadata_changes`。下一次用 `view.version` 继续。
5. 核对任务本身的结果，例如输出文件摘要、目标订单号或结果行数。页面稳定只能说明多次采样一致。提交、保存之类的操作仍须独立核对结果。等待超时、断线或版本失效时，切勿据此重复执行上一条命令。

## 哪些情况会停止

- `settle_ms` 默认为 0，保留旧版首个变化和超时响应。启用后可选 100 至 5000 毫秒，且不能超过 `timeout_ms`。轮询间隔允许 100 至 2000 毫秒，旧模式下限为 250 毫秒。等待预算上限为 10 秒。Windows 单次枚举可能跨过期限。
- `ready_text` 仅在启用稳定等待时可用。它按原文精确匹配一个已启用控件，可加 `ready_role` 限制同一控件的角色。基线中已有相同的可用文字时，必须先观察到它消失或禁用，随后恢复。整个过程只看选定范围。`actionable_only=true` 会过滤普通文字标签。
- 指定就绪文字时需要完整的范围。若当前页有偏移或仍有下一页，返回 `resync_required / ready_requires_complete_page`。可以缩小到一个完整的面板或子树，或用 `wait_for_target` 单独查找大窗口中的目标。子树快照只适合读取。
- `timeout` 在新模式下不附带观察编号。`unchanged` 表示未变，`reverted` 表示已退回基线，`not_stable` 表示仍在变化。就绪文字缺失、禁用、重名或未经历新一轮变化时，分别返回 `ready_target_missing`、`ready_target_disabled`、`ambiguous_ready_target`、`ready_target_not_rearmed`。
- 父面板消失、范围或基线失效时重新定位。不能自动改成全屏搜索。窗口不可用时核实原窗口。脚本遇到无法判定的新布局时，再给 AI 最小必要的结构证据。

单靠等待静止有局限。在一次 Win32 试验中，“加载中”持续了 220 毫秒，只设 200 毫秒的稳定时长，程序在第 208 毫秒返回了占位文字。加上就绪条件后，短暂变化会退回基线。即使两个条件都成立，若业务程序先展示就绪文字又长时间停在半成品，仍须靠结果核对发现。轮询之间出现再消失的内容也可能漏掉。

## 2026 年 12 月 15 日实测

使用两版 Windows x64 单文件程序，在同一台开发机的独立桌面创建真实 WinForms 控件。测试只操作自己的虚构样例。每版各运行三轮，每轮在两个后端分别跑八个场景。每次从一次等待请求发出开始计时。旧版按首个变化返回，符合原接口约定。

| 情形 | 旧版首个变化 | 启用两项条件后的结果 |
| --- | --- | --- |
| 慢加载，约 1050 毫秒填完 | 3 至 25 毫秒返回占位文字 | 6 次均为最终行，1356 至 1484 毫秒 |
| 快加载，约 260 毫秒填完 | 2 至 28 毫秒返回占位文字 | 6 次均为最终行，535 至 703 毫秒 |
| 回退、短暂就绪、重名、一直加载、旧就绪文字残留、未变化 | 前五种在首个变化时返回，未变化超时 | 共 36 次均未交出可操作快照 |

成功请求在 MCP 内部采样 3 至 7 次。调用方拿到一份相对原始基线的变化，测试器将 `structuredContent` 重新序列化后为 638 至 695 字节。超时摘要为 95 至 111 字节。该大小只适用于这个小窗口，不包括协议封装，也没有换算成模型 token。

另用 GUI 默认的 Streamable HTTP 只读接口跑了三轮。服务在 815 至 842 毫秒内等到指定面板的一行变化。期间运行环境查询耗时 3 至 18 毫秒。面板移除后返回 `parent_unavailable`，没有选取另一处同名文字。服务器会在采样间隔让出执行机会，单次 Windows 调用期间仍可能等待。

第二台 Windows 电脑的非交互会话不具备可见窗口站。使用相同桌面逻辑的独立打包程序，经两个后端各验证 7 项拒绝或重新同步检查。六种示例分支的离线预演均未执行操作。该组检查不计入可见桌面的加载试验。

本轮还在独立桌面运行了 227 项源码测试，无跳过项。单文件只读入口列出 22 个工具，拒绝 8 个操作工具。RichEdit 和 WPF 各读回 36 段、1475 个字符。WPF 整窗访问 10 个节点，指定分支访问 1 个。

## 离线 OCR 的复核标记

模型仍在本机运行。看到以下提示时，应先核对原图或相应控件，不能仅凭文字候选点击。程序保留原图坐标，补读限于调用方选中的区域。

| 标记 | 返回内容 |
| --- | --- |
| `possible_partial_label` | 原文可能残缺。保留初读结果，重新确认区域 |
| `recovered_label_verify` | 两个检测器在同一行找到相符的两词标签。它们共用识别模型，返回的补读结果仍需核实 |
| `conflicting_label` | 两种读法与初读存在冲突。保留初读文字及原有坐标，另附 `candidate_text` 和 `candidate_confidence` 供复核 |

在俄语模式下，补读只针对小范围纯色单行文字。单词有遗漏时，程序用原图再读，临时关闭文字自动转向。两词有冲突时，程序另核对整行和另一检测器的结果。弱词的备选读法仅限字母。若文字跨行、边框清晰、字间空隙过大或两种补读互相矛盾，就不提供冲突候选。

本机用程序附带模型的相同字节运行源码测试，输入是生成的文字卡，测试期间禁止网络连接。未从用户屏幕采图。

- 简体中文、繁体中文、英文、法文小标签共 96 张，96 张文字匹配。俄语基础组 136 张，初读 129 张匹配，补读后 136 张匹配。对比忽略空格。
- 另测 216 张不同字体、字号和底色的俄语卡片。初读文字匹配 198 张。18 处错读中，17 处另给出与标准答案相同的候选，剩余 1 处只给出不完整警告。候选不计入初读命中数。
- 对额外 54 张含相邻按钮、边框或多行文字的卡片，新增的补读分支没有合并标签。上述数字不能推算真实应用的 OCR 准确率。

[原始统计和校验值](settled-results.json) · [WinForms 样例](../examples/SettledReadFixture.cs) · [独立桌面测试](../examples/run_settled_read.py) · [GUI 接口测试](../examples/run_settled_http.py)

## 在源码环境复验

在已安装项目依赖和 .NET Framework 编译器的 Windows x64 开发环境运行。测试会建立临时用户配置和独立桌面，不切换到该桌面。输出文件须为新文件。

```powershell
python -B -m examples.run_guarded_tests --private-gui
python -B -m examples.run_settled_read .\WindowsDesktopDelta.exe --output .\result-a4.json
python -B -m examples.run_settled_http .\WindowsDesktopDelta.exe
python -B -m examples.check_offline_models --exe .\WindowsDesktopDelta.exe --output .\ocr.json --sweep
python -B -m examples.check_upright_labels --exe .\WindowsDesktopDelta.exe --output .\ocr-extra.json
```

对照早期版本可给第二条命令指定旧 EXE、不同的结果文件和 `--baseline`。不要把真实应用或业务资料放入测试器。
