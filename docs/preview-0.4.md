# Windows Desktop Delta 0.4 preview

[Windows x64 EXE](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/WindowsDesktopDelta.exe) · [English demo](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/DesktopDelta-0.4-en.mp4) · [中文演示](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/DesktopDelta-0.4-zh.mp4) · [Release notes](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/tag/v0.4.0a5)

## What the demo proves

Parcel Desk is a synthetic WinForms application with three pages. The demo uses an inactive Windows desktop and an isolated data directory. A simulator supplies the foreground and pointer observations to the learning code. The images come from the fixture's own client area. The video adds a pointer, a route diagram and captions. The packaged EXE executes the verification and replay through MCP over stdio. No model is in this loop.

| Phase | Independent check | Observed result |
| --- | --- | --- |
| Learn on order 1042 | Observe list → details → tracking twice, with a return to the list in between | 3 pages, 3 directed edges. Zero candidates after pass one. A two-step draft after pass two. |
| Review and verify on 2087 | Require exactly the two expected button names, roles, operations and page changes. Execute `verify_recipe` and bind `parcel.track`. | 2 verified steps, binding saved |
| Restart and replay on 7316 | Start a new process with just five task tools. Invoke `run_task`. Compare its receipt with the fixture's own log. | 2 verified steps and one invocation per button |
| Retry and restart | Submit the same request ID and parameters, then start a fresh service and read the receipt. | 0 extra clicks, status `verified` after restart |
| Change the layout on 9000 | Present two buttons called `Open order` on a previously unregistered layout. | `no_match` and 0 clicks |

[Run log](parcel-demo.json) · [Learning and replay code](../examples/run_parcel_demo.py) · [Fixture](../examples/ParcelFixture.cs)

The verified condition here is navigation. Each demo window already has one selected order. A real application must check the expected record and business outcome separately before a consequential action. Two passes are sufficient for this fixture. Quick transitions, identical page structures and controls without accessibility information can make other workflows ambiguous or invisible. [Multi-app evaluation](multi-app-validation.zh-CN.md)

## Try it on Windows

For a quick look at branching without desktop actions, use PowerShell in the folder containing the EXE.

```powershell
.\WindowsDesktopDelta.exe --preview --demo --case multi --steps | ConvertFrom-Json
```

To reproduce the measurements, use the v0.4.0a5 source checkout in an interactive x64 Windows session with Python and the .NET Framework 4.x x64 compiler. Put the release EXE in the checkout's `dist` directory or set `$exe` to its actual path. The samples need new output paths on each run. They create their own temporary desktop and programs. They do not switch to that desktop or send global mouse or keyboard input.

```powershell
py -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install .
$exe = (Resolve-Path .\dist\WindowsDesktopDelta.exe).Path
& $py -m examples.run_parcel_demo --exe $exe --output .\dist\parcel-proof --frames
& $py -m examples.run_background_demo --exe $exe --output .\dist\covered-proof.json
```

Compare `parcel-proof\result.json` and `covered-proof.json` with the linked files. Check `exe_sha256` against [the release checksums](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/SHA256SUMS.txt). A local rebuild can have a different hash.

### Optional PowerShell walkthrough

To try a second, synthetic WPF order workflow without installing Python, download the [versioned source ZIP](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/archive/refs/tags/v0.4.0a5.zip) and put the matching EXE in its extracted root. From there run the following command on an idle test desktop. It creates temporary visible sample windows and uses a separate stdio process. The current GUI access mode does not apply to this test.

```powershell
.\examples\Test-DesktopDelta.ps1 -Exe .\WindowsDesktopDelta.exe -AsJson
```

## Covered windows

A second process fully covered each target on the inactive test desktop. The test checked window bounds, stacking order and hit testing. It sent control operations, then checked the text and the button result. No foreground window existed on this desktop. A measured activation is an event reported by the sample app. This experiment cannot establish whether a different app will take keyboard focus during normal use.

| Target | Provider | Result | Activation reported |
| --- | --- | --- | --- |
| Native Win32 | Win32 | Input read back and button ran once | None in this run |
| WinForms | UI Automation | Input read back and button ran once | During button invocation |
| WPF | UI Automation | Input read back and button ran once | During editing |
| WinForms | Win32 | `edit_not_exposed`, stopped before clicking | No edit attempted |

[Run log](covered-demo.json) · [Test](../examples/run_background_demo.py) · [Fixture](../examples/CoveredFixture.cs)

Use explicit control methods when available. Coordinates and focused typing require the correct foreground window. A covered target, a minimized application, a locked session and a custom-drawn control are different cases. Do not fall back to foreground input while someone else is using the computer without permission.

## Local scripts with pairing

The GUI can protect its HTTP endpoints with a Windows user key. Start the EXE with `--paired` once. Use the trusted local EXE as the header helper. These examples only list metadata and do not execute a task.

```powershell
$exe = (Resolve-Path .\dist\WindowsDesktopDelta.exe).Path
.\examples\Invoke-DesktopRecipe.ps1 -PairedExe $exe -ListMaps -AsJson
.\examples\Invoke-DesktopRecipe.ps1 -PairedExe $exe -ListTasks -AsJson
```

The map command uses the read endpoint. The task command uses the task endpoint. Full GUI access exposes both. Other modes expose only their respective capabilities. Pass `-Port` if you changed the default. The client disables proxying and redirects. Keep the helper's output private. Pairing does not isolate programs running as the same Windows user.

Codex retrieves [server instructions during initialization](https://developers.openai.com/codex/mcp). The paired URL follows the current mode and supplies instructions for that tool set. A project can keep its own approval policy. Avoid saving a machine-specific URL, the setup prompt, or credentials in global memory.

## 中文复现说明

演示使用自建订单软件。学习阶段模拟前台和指针信号，验证与重放阶段由发布版 EXE 真实调用控件。视频在程序导出的画面上叠加了鼠标、路径图和字幕。实验没有使用真实订单，也没有让模型选择下一步。

按上面的 PowerShell 命令运行即可生成独立结果。第一次观察只建立地图，第二次观察才得到两步草稿。脚本用预先限定的按钮和页面变化条件审核样例，核准后调用 `verify_recipe` 实际执行并登记规则。换单后两步都通过，同一请求重试没有新增点击。另一个布局里存在两个同名按钮，因缺少匹配的已验证规则，执行前就停止了。

这次只验证了导航。真实流程还应检查目标记录、操作内容和业务回执。切换窗口、极短的中间页或结构相同的页面都可能影响学习。遮挡实验在无前台窗口的独立桌面进行，WinForms 和 WPF 都报告过激活事件。有人正在使用电脑时，请先确认能否接管前台。

配对后脚本用 `-PairedExe` 指向可信的本机 EXE。查地图需要只读或完整模式，查任务需要仅任务或完整模式。若要停止客户端访问，在 GUI 点「停止服务」。另行启动的 stdio 进程需由对应客户端停止。「页面地图」中的暂停开关单独控制学习。

[中文首页](../README.zh-CN.md) · [规则、任务与回滚](workflows.zh-CN.md) · [异步等待](settled-reads.zh-CN.md)
