# Windows Desktop Delta MCP

**Learn a Windows workflow. Verify it once per layout. Replay it from a script without an LLM.** [简体中文](README.zh-CN.md)

[Download the 0.4 preview for Windows x64](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/WindowsDesktopDelta.exe) · [Checksums and release notes](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/tag/v0.4.0a5) · [42-second demo, MP4](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/DesktopDelta-0.4-en.mp4) · [Stable 0.2](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/tag/v0.2.0)

[![Delta learns Orders → Order details → Tracking, runs a new order, then stops on an unknown layout. Animated preview of the synthetic demo.](docs/parcel-demo-en.gif)](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/download/v0.4.0a5/DesktopDelta-0.4-en.mp4)

Choose the apps Delta can learn from. As you work, it keeps a local page map for each approved app that comes to the foreground. Repeated paths can turn into **drafts**. Review the targets, test the result on safe data and bind the verified recipe to a task. Your script can then run that task without sending the screen to a model.

In the [Parcel Desk example](docs/preview-0.4.md), two passes through a synthetic Windows app produced a two-step draft. After verification and a restart, the packaged EXE opened tracking for a new order. **2/2 steps passed.** Replaying the same request added **0 clicks**. An unfamiliar layout with two *Open order* buttons returned `no_match` before clicking. The demo uses simulated training input and real MCP calls. [Result JSON](docs/parcel-demo.json) · [Reproduce it](examples/run_parcel_demo.py)

Delta also reads Win32 and UI Automation controls, compares snapshots and runs offline OCR on selected regions. A visible control can sometimes be used while covered. The application may still activate a window. [Covered-window tests](docs/preview-0.4.md#covered-windows) · [Workflow design in Chinese](docs/rules.zh-CN.md)

## Try it locally

The single EXE includes the runtime and OCR models. Double-click to open the GUI in your Windows session. A new profile starts in read-only mode with an empty learning list. To explore a branch without opening the GUI, connecting an AI client or sending desktop actions, run this in PowerShell.

```powershell
.\WindowsDesktopDelta.exe --preview --demo --case multi --steps | ConvertFrom-Json
```

[Offline examples](examples/preview_recipe.md) · [Learning and replay](docs/workflows.zh-CN.md) · [What can be missed](docs/multi-app-validation.zh-CN.md) · [Interactive map in Chinese](docs/learning-atlas.zh-CN.html)

### Connect Codex with local pairing

1. Keep the EXE at a stable path. If the GUI is already open, close it before launching `.\WindowsDesktopDelta.exe --paired`. The paired service requires authentication on every route. The GUI remembers pairing for this Windows user.
2. Click **Copy Codex config**. Add the block **once** to your user `~/.codex/config.toml`, replacing any existing `[mcp_servers.windows-desktop-delta]` block. The [local header helper](https://developers.openai.com/codex/mcp) supplies authentication through a pipe. Do not paste its output into a chat or save it in instructions.
3. Open a new Codex session. The GUI uses `http://127.0.0.1:17867/active/mcp` by default. This **Streamable HTTP** endpoint follows the selected access mode. At initialization the server supplies mode-specific instructions. No global memory entry is needed. Refresh the client after changing modes if its tool list is cached.

The key is stored under `%LOCALAPPDATA%\Windows Desktop Delta\http-pair.bin` with Windows user protection. A program running as that user can also request headers. Only connect clients you trust. If you change the EXE path or port, update the existing client entry.

### Control access in the GUI

| Access | Dedicated path | Tools | Scope |
| --- | --- | ---: | --- |
| Read only | `/read-only/mcp` | 22 | Read windows, maps, rules and evidence |
| Bound tasks only | `/tasks/mcp` | 5 | Find tasks and windows, execute a bound task and recover its status or output |
| Allow desktop actions | `/mcp` | 29 | Click, enter text, verify recipes and change bindings. The other two paths are also available |

Click **Stop server**, choose the access level or port, then start the server again. Minimize to keep it running. Closing the GUI stops its HTTP service. Stop does not undo a dispatched action. Pause observation separately in **Page map**. Task mode can still perform real actions.

![Paired Delta GUI in read-only mode on a temporary demo port](docs/gui-en.png)

### Other clients and transports

With a fresh **unpaired** profile, the GUI offers an HTTP setup prompt and copyable commands. Loopback HTTP without pairing accepts requests from other local processes. Keep the port private. For unpaired HTTP, use the dedicated path for the mode you chose and update it when switching modes. Choose only one registration per client.

```powershell
codex mcp add windows-desktop-delta --url http://127.0.0.1:17867/read-only/mcp
claude.cmd mcp add --transport http windows-desktop-delta http://127.0.0.1:17867/read-only/mcp
claude.cmd mcp add --transport stdio windows-desktop-delta -- 'C:\Tools\WindowsDesktopDelta.exe' --mcp --read-only
```

With stdio, the client starts a separate process. **The GUI stop button and its access setting apply only to the GUI's HTTP service.** Use `--mcp --read-only` or `--mcp --tasks-only` to limit a stdio instance. Bare `--mcp` exposes desktop actions.

### Check before acting

On a read or action endpoint, start with `desktop_overview(context_only=true)`. Stop on `unavailable`. Verify the target window separately. For a page that loads in stages, pass the `version` from `inspect_window` as `since_version` to `wait_for_control_change` with `settle_ms` and a unique `ready_text`. When using this mode, require `settled=true` and independently check the expected outcome. [Settled reads in Chinese](docs/settled-reads.zh-CN.md)

In task mode start with `list_tasks` and `task_windows`. After a timeout check `read_task_status` first. Reuse a request UUID only for the same operation and arguments. Direct clicks and text entry have no request-ID protection.

## Languages

Choose **简体中文**, **繁體中文**, **English**, **Русский** or **Français** in the launcher. The default follows the Windows display language. Changing languages updates the window and copyable connection prompt immediately and preserves the running server.

Native controls return their original text. For offline OCR, `capture_region` accepts `language` values `zh-CN`, `zh-TW`, `en`, `ru` and `fr`. The default `auto` uses the launcher language. Set it explicitly when reading an app in another language. Russian uses the bundled East Slavic recognition model. OCR returns text boxes and confidence scores.

Compact labels use a smaller detection size. A word with `review=possible_partial_label` may be missing text. Check the original region or its accessible controls before acting on it. `ocr_reused=true` means the same window region, pixels and language matched a recent result.

## Read a web page or a document

1. Use `desktop_overview` to select a window and `inspect_window(hwnd=…, pid=…, limit=1)` to obtain an `observation_id`. A small response still allows you to search the captured window.
2. Call `find_controls(observation_id=…, role="Document")` or search by text. An optional `root_id` restricts the search to a subtree. Search uses captured data and preserves the user's focus and scroll position.
3. Call `read_element_text(observation_id=…, element_id=…, limit=1500)`. Use the returned `text_id` and `next_offset` to continue the same reading. The result identifies its source, including UI Automation TextPattern, native Windows RichEdit or text exposed in the observed document subtree. A web app controls which elements it exposes to Windows.

On a fresh Chromium UI Automation reading, a window shell or a document node with no meaningful children triggers one follow-up after 350 ms. Both samples target the same window and preserve focus. A populated tree returns immediately. The result includes `web_content` and `samples_this_call`.

If the app already shows a toolbar while the content you need is loading, call `wait_for_target(hwnd=…, pid=…, role="Text", query="Ready", exact=true)`. An input can also match an exact accessible `name`, `expected_value` and `enabled` state. The wait searches beyond the previous response's offset and limit. Set `timeout_ms` for the polling deadline. An individual Windows provider call can run beyond it.

To watch one branch, find its ID in a window snapshot, then call `inspect_window(hwnd=…, pid=…, observation_id=…, live_root_id=…)`. This reads the live descendants of that specific control. Use its `version` for subsequent branch deltas, or use `wait_for_target` with `observation_id` and `root_id`. A missing branch requires a fresh window observation. Cached paging uses zero enumerations. `include_metrics=true` reports the number of nodes visited and the time spent enumerating. Acquire a full-window observation before calling `act`.

For an exported HTML or DCWriter XML document, use **Choose file** in the launcher. Call `read_export()` for its `document_id`, then pass that ID to request text blocks, fields or table cells. For example, `kind="cell", table=1, row=2, column=1` reads the first cell in the second row. Pass the returned `next` offsets to continue. Selecting a different file invalidates the previous ID. This reader works with a local export up to 16 MiB and accepts no file path from the MCP client.

## Learn from multiple applications

1. Open **Page map**, select a running program and click **Add app**. Repeat for other programs you want to observe. Only the local operator can change this list.
2. Minimize the launcher and work normally. Desktop Delta observes one approved foreground application at a time. App switches, pauses and detected recipe runs break the current path. You can browse any map independently.
3. Select an app to see its pages and transitions. Expand a page to inspect commands and incoming routes. Review flags highlight multiple entrances, possible counter variants and unconfirmed commands. The original IDs and verified recipes stay intact.
4. Pause individual apps or the whole list. **Resume all** respects individual pauses. Settings persist across restarts. Removing an app retains its data. Clearing a map requires a pause and confirmation. Stopping the HTTP service leaves local learning available.

The launcher stores a local index and one SQLite database per application under `%LOCALAPPDATA%\Windows Desktop Delta\maps\`. Windows application IDs take precedence over normalized executable paths. Apps using the same host can share a map. Moving an unpackaged program may start a new map. Passive learning skips screenshots and excludes field values and document bodies from the map. App-supplied control names and identifiers can contain sensitive data.

Start with `list_page_maps()`. Pass `app_id` and the current `map_id` to `read_page_map` or `read_workflow_candidates`. For the page index, set `review=true` to get review flags or `include_labels=true` to add short command labels. Supply a `page_id` for details. Refresh the map token after a restart. Stdio accepts a session-specific list, for example `--map-pid 1234 --map-pid 5678` with actual running process IDs. [Isolated Windows replay](examples/run_learning_replay.py) · [Dedicated desktop test](examples/run_learning_benchmark.py)

### Replay verified workflows with a script

Open **Task library** after demonstrating a path at least twice. Review the draft, replace any business data in selectors and define the desired outcome. `verify_recipe` runs the actions for one path. Register the resulting verification UUID with `bind_recipe_variant`. Separate layouts can share one task key. Unrecognized layouts stop before dispatch. [Earlier layout tests in Chinese](docs/layout-variants.zh-CN.md)

A query can open a record, return multiple rows or find no results. Use `verify_path` to check each intended branch, `row_match` to select one exact key and `read_fields` to check the resulting record and return only the needed fields. Paging over observed rows checks the table version. Record values are returned to the caller and excluded from receipts. [WPF example](examples/run_query_smoke.py) · [Scripted error handling](examples/triage_recipe_evidence.py)

Once a task is bound, switch to **Bound tasks only**. This PowerShell example assumes the caller has chosen the correct window and supplied the parameters declared by the task. For paired HTTP, append `-PairedExe $exe` to each invocation, with `$exe` set to the trusted executable path. [Paired script examples](docs/preview-0.4.md#local-scripts-with-pairing)

```powershell
.\examples\Invoke-DesktopRecipe.ps1 -ListTasks
.\examples\Invoke-DesktopRecipe.ps1 -FindTaskWindows orders.lookup
$requestId = [guid]::NewGuid()
.\examples\Invoke-DesktopRecipe.ps1 -TasksOnly -TaskKey orders.lookup -RequestId $requestId -ProcessId $processId -WindowHandle $hwnd -Parameters $params
.\examples\Invoke-DesktopRecipe.ps1 -TasksOnly -Status -RequestId $requestId
```

Persist the UUID before the first call. Reuse it with the exact task key and arguments after a lost response. `-ReadResult` performs a fresh read of the matching record when the original recipe declared an identity field.

A recipe can select an available toolbar or native menu command from the saved application map. Demonstrate the entrances, then use `verify_recipe` to exercise each layout and route. `read_recipes(recipe_id=…)` lists successful paths in `verified_routes`. A possible dispatch switches the runner to observing the outcome. Native Save As recipes can also declare a file collision policy. [Branch configuration and acceptance tests](docs/branch-validation.md)

The preview was tested with both GUI/HTTP and stdio, including a full app and recorder restart. [Test results and reproduction](docs/page-map-validation.md)

A script or an operator defines a recipe from the observed route. Call `recipe_context(hwnd, pid)` for the application, page and available control selectors. The `uia` view shares page IDs with the map. For a native file dialog, `provider="win32"` exposes its native control IDs. Use the same provider for a page guard and its control.

1. Define the steps and how to check each one. For **Save As**, click the toolbar button, wait for the newly owned dialog, fill and read back the filename, then press **Save** and check the file's SHA-256. If a toolbar's UIA invocation blocks until its modal dialog closes, declare `method="foreground_click"` on that step. At runtime the service uses the live control bounds and checks the accessible control under the pointer. The recipe stores no coordinates.
2. Call `verify_recipe` on the action endpoint. This executes the candidate. After all checks pass, the library saves it locally and returns a `recipe_id`. Open **Task library → Verified** in the launcher or call `read_recipes(app_id=…)` to find it again.
3. After reopening the same application, pass its current PID and HWND, the saved ID and new parameters to `run_recipe`. Keep one request UUID for each intended run. On timeout or reconnect, use the same UUID and values. The service can reconcile a delayed output file without clicking Save again. A fresh UUID starts a separate run.

PowerShell can run a verified recipe with the launcher on its default port. Keep the UUID with the job. Supply the parameter names and expected file hash from that recipe.

```powershell
$requestId = [guid]::NewGuid()
$job = @{ output = $outputPath; hash = $expectedSha256 }
.\examples\Invoke-DesktopRecipe.ps1 -RequestId $requestId -RecipeId $recipeId -ProcessId $processId -WindowHandle $hwnd -Parameters $job
.\examples\Invoke-DesktopRecipe.ps1 -RequestId $requestId -Status
```

The database at `%LOCALAPPDATA%\Windows Desktop Delta\recipes.sqlite3` stores selectors, names and execution receipts. Runtime argument values are excluded. An application can put business data in a control label. A receipt's `next_action` tells the script when to finish, back off, read status, recheck a file or request a decision. Routine execution uses no model. [Receipt handling (Chinese)](docs/recipes-validation.md#上层脚本如何处理结果) · [PowerShell client](examples/Invoke-DesktopRecipe.ps1)

## A Save As workflow

With actions enabled on `/mcp`, the client identifies its target window, reads the filename field and calls `act` to fill it. The action returns the field's readback and a new observation for clicking **Save**. An overwrite dialog can arrive with the result. The client can wait for the expected file hash to verify that the application finished writing.

| Task | Tools |
| --- | --- |
| Identify the foreground window and inspect native controls | `desktop_overview`, `inspect_window` |
| Search a captured tree, page through live control text or a selected export | `find_controls`, `read_element_text`, `read_export` |
| Wait for a specific field or inspect a recorded page graph | `wait_for_target`, `read_page_map` |
| Invoke controls, set values and follow dialogs | `act`, `wait_for_control_change`, `wait_for_owned_window`, `wait_for_foreground_change` |
| Read and operate a custom-drawn region | `capture_region`, `click_at`, `type_at_focus` |
| Verify a local output file | `inspect_output_file`, `wait_for_output_file` |
| Learn and inspect workflows | `recipe_context`, `read_fields`, `read_workflow_candidates`, `read_recipes` |
| Author and run verified workflows | `verify_recipe`, `run_recipe`, `read_recipe_output`, `read_recipe_history` |
| Manage entry layouts | `select_recipe_variant`, `bind_recipe_variant`, `read_variant_history`, `change_recipe_variant` |
| Use a bound task on `/tasks/mcp` | `list_tasks`, `task_windows`, `run_task`, `read_task_status`, `read_task_output` |

Call `inspect_window` with `since_version` on the same scope to get `upserted`, `removed_ids`, `metadata_changes` and optional `element_order`. A missing version yields a fresh baseline. A region capture uses window-local physical pixels. Coordinate actions consume snapshots and recheck the visible target before dispatch. A blocked action calls for a new reading. After an unknown outcome, inspect the result before retrying.

## Run from source

Use Python 3.10 or later on Windows in the interactive user session. From the checkout, run the following commands.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[ocr]"
.\.venv\Scripts\python.exe -m desktop_core.gui
```

To install the core reader without OCR, use `pip install .`. For read-only stdio, launch Python with `["-m", "desktop_core.mcp_server", "--read-only"]` or the release executable with `["--mcp", "--read-only"]`. Use `--mcp --tasks-only` for the compact stdio interface. The existing `--mcp` executable invocation retains desktop actions. The GUI and stdio launcher accept `--document PATH` to select one local export at startup.

## Test and build

The read example uses a native RichEdit fixture. Supply `--browser` with an Edge or Chrome executable to also test an H5 document in an isolated browser profile. The Save As example uses the action-enabled endpoint and writes a temporary file. Keep **Desktop MCP save test** visible in the foreground for the visual test. It checks multilingual text entry, five OCR samples, cache reuse, a coordinate click, Save As, overwrite confirmation and the final SHA-256. Without `--url` the examples use stdio.

```powershell
.\.venv\Scripts\python.exe -m examples.run_guarded_tests
```

Use `--private-gui` to include Tk on a separate inactive Windows desktop. This command isolates local preferences and skips real Tk windows by default. Add `--gui` only on a designated Windows test session. The HTTP examples below assume unpaired local endpoints and create test windows and the visual tests use foreground input.

```powershell
.\.venv\Scripts\python.exe -m examples.run_mcp_read_smoke --url http://127.0.0.1:17867/read-only/mcp --browser "C:\Program Files\Google\Chrome\Application\chrome.exe"
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --visual --url http://127.0.0.1:17867/mcp
.\.venv\Scripts\python.exe -m pip install ".[ocr,build]"
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm packaging/WindowsDesktopDelta.spec
```

The build creates `dist\WindowsDesktopDelta.exe`. Release builds use 64-bit Python 3.14 on Windows. The example prints the UTF-8 byte sizes of the baseline, unchanged delta and filename edit for its small control page. Those measurements cover only the control payload.

The [four-scene benchmark script](examples/benchmark_reading.py) measures timings, UTF-8 bytes and tokenizer counts across Win32, Chromium H5, RichEdit and custom-drawn OCR. Install the `benchmark` extra and pass a Chrome or Edge path with `--browser`.

Released under Apache License 2.0. Dependency licenses and model notices accompany the executable. [License](LICENSE) · [Russian OCR attribution](desktop_core/ocr_models/NOTICE.md)
