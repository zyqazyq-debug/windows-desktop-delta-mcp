# Windows Desktop Delta MCP

Read a Windows desktop from an AI client using one x64 executable. Start with a window or a subtree, search its snapshot, page through text and ask for changes. Offline OCR covers custom-drawn regions. The launcher starts in read-only mode on first use. [简体中文](README.zh-CN.md)

## Connect the desktop

1. Download and double-click **WindowsDesktopDelta.exe** in the Windows session you want to use. The executable includes the runtime and offline OCR models. [Download the EXE](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest/download/WindowsDesktopDelta.exe) · [Release and SHA-256](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest)
2. When the launcher shows **Running · Local only**, copy its connection prompt into an AI client that can configure MCP. You can also add a **Streamable HTTP** server in your client's settings. The default read-only URL is `http://127.0.0.1:17867/read-only/mcp`. The client must be able to reach loopback on the same Windows machine.
3. With Codex, copy the command from the launcher or run the command below. List the connected tools and look for `desktop_overview` and `inspect_window`.

```powershell
codex mcp add windows-desktop-delta --url http://127.0.0.1:17867/read-only/mcp
```

Minimize the launcher to keep the server running. Closing the window stops it. To change the port, stop the service, enter the new port, restart and update the client URL. The launcher remembers the new port.

The read-only endpoint registers 11 tools. To enable clicks, text entry and native control actions, stop the service, select **Allow desktop actions** and restart. Connect the action client to `/mcp` for all 14 tools. The launcher remembers the checkbox. Clients connected to `/read-only/mcp` keep their read-only tool set. When actions are disabled, the older `/mcp` URL also serves the 11 read tools.

![English Windows Desktop Delta launcher](docs/gui-en.png)

## Languages

Choose **简体中文**, **繁體中文**, **English**, **Русский** or **Français** in the launcher. The default follows the Windows display language. Changing languages updates the window and copyable connection prompt immediately and preserves the running server.

Native controls return their original text. For offline OCR, `capture_region` accepts `language` values `zh-CN`, `zh-TW`, `en`, `ru` and `fr`. The default `auto` uses the launcher language. Set it explicitly when reading an app in another language. Russian uses the bundled East Slavic recognition model. OCR returns text boxes and confidence scores.

## Read a web page or a document

1. Use `desktop_overview` to select a window and `inspect_window(hwnd=…, pid=…, limit=1)` to obtain an `observation_id`. A small response still allows you to search the captured window.
2. Call `find_controls(observation_id=…, role="Document")` or search by text. An optional `root_id` restricts the search to a subtree. Search uses captured data and preserves the user's focus and scroll position.
3. Call `read_element_text(observation_id=…, element_id=…, limit=1500)`. Use the returned `text_id` and `next_offset` to continue the same reading. The result identifies its source, including UI Automation TextPattern, native Windows RichEdit or text exposed in the observed document subtree. A web app controls which elements it exposes to Windows.

On a fresh Chromium UI Automation reading, a window shell or a document node with no meaningful children triggers one follow-up after 350 ms. Both samples target the same window and preserve focus. A populated tree returns immediately. The result includes `web_content` and `samples_this_call`. Reusing an observation takes zero new samples. An empty second sample describes the current observation only. Use `wait_for_control_change` with the returned version when waiting for later content.

For an exported HTML or DCWriter XML document, use **Choose file** in the launcher. Call `read_export()` for its `document_id`, then pass that ID to request text blocks, fields or table cells. For example, `kind="cell", table=1, row=2, column=1` reads the first cell in the second row. Pass the returned `next` offsets to continue. Selecting a different file invalidates the previous ID. This reader works with a local export up to 16 MiB and accepts no file path from the MCP client.

## A Save As workflow

With actions enabled on `/mcp`, the client identifies its target window, reads the filename field and calls `act` to fill it. The action returns the field's readback and a new observation for clicking **Save**. An overwrite dialog can arrive with the result. The client can wait for the expected file hash to verify that the application finished writing.

| Task | Tools |
| --- | --- |
| Identify the foreground window and inspect native controls | `desktop_overview`, `inspect_window` |
| Search a captured tree, page through live control text or a selected export | `find_controls`, `read_element_text`, `read_export` |
| Invoke controls, set values and follow dialogs | `act`, `wait_for_control_change`, `wait_for_owned_window`, `wait_for_foreground_change` |
| Read and operate a custom-drawn region | `capture_region`, `click_at`, `type_at_focus` |
| Verify a local output file | `inspect_output_file`, `wait_for_output_file` |

Call `inspect_window` with `since_version` on the same scope to get `upserted`, `removed_ids`, `metadata_changes` and optional `element_order`. A missing version yields a fresh baseline. A region capture uses window-local physical pixels. Coordinate actions consume snapshots and recheck the visible target before dispatch. A blocked action calls for a new reading. After an unknown outcome, inspect the result before retrying.

## Run from source

Use Python 3.10 or later on Windows in the interactive user session. From the checkout, run the following commands.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[ocr]"
.\.venv\Scripts\python.exe -m desktop_core.gui
```

To install the core reader without OCR, use `pip install .`. For read-only stdio, launch Python with `["-m", "desktop_core.mcp_server", "--read-only"]` or the release executable with `["--mcp", "--read-only"]`. The existing `--mcp` executable invocation retains desktop actions. The GUI and stdio launcher accept `--document PATH` to select one local export at startup.

## Test and build

The read example uses a native RichEdit fixture. Supply `--browser` with an Edge or Chrome executable to also test an H5 document in an isolated browser profile. The Save As example uses the action-enabled endpoint and writes a temporary file. Keep **Desktop MCP save test** visible in the foreground for the visual test. It checks multilingual text entry, five OCR samples, cache reuse, a coordinate click, Save As, overwrite confirmation and the final SHA-256. Without `--url` the examples use stdio.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m examples.run_mcp_read_smoke --url http://127.0.0.1:17867/read-only/mcp --browser "C:\Program Files\Google\Chrome\Application\chrome.exe"
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --visual --url http://127.0.0.1:17867/mcp
.\.venv\Scripts\python.exe -m pip install ".[ocr,build]"
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm packaging/WindowsDesktopDelta.spec
```

The build creates `dist\WindowsDesktopDelta.exe`. Release builds use 64-bit Python 3.14 on Windows. The example prints the UTF-8 byte sizes of the baseline, unchanged delta and filename edit for its small control page. Those measurements cover only the control payload.

Released under Apache License 2.0. Dependency licenses and model notices accompany the executable. [License](LICENSE) · [Russian OCR attribution](desktop_core/ocr_models/NOTICE.md)
