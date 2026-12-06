# Windows Desktop Delta MCP

Give an AI client access to native Windows controls, offline OCR and verified desktop actions through a single Windows x64 executable. A client can request one window, one subtree or the changes since its last observation. [简体中文](README.zh-CN.md)

## Connect the desktop

1. Download and double-click **WindowsDesktopDelta.exe** in the Windows session you want to use. The executable includes the runtime and offline OCR models. [Download the EXE](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest/download/WindowsDesktopDelta.exe) · [Release and SHA-256](https://github.com/zyqazyq-debug/windows-desktop-delta-mcp/releases/latest)
2. When the launcher shows **Running · Local only**, copy its connection prompt into an AI client that can configure MCP. You can also add a **Streamable HTTP** server in your client's settings. The default URL is `http://127.0.0.1:17867/mcp`. The client must be able to reach loopback on the same Windows machine.
3. With Codex, copy the command from the launcher or run the command below. List the connected tools and look for `desktop_overview` and `inspect_window`.

```powershell
codex mcp add windows-desktop-delta --url http://127.0.0.1:17867/mcp
```

Minimize the launcher to keep the server running. Closing the window stops it. To change the port, stop the service, enter the new port, restart and update the client URL. The launcher remembers the new port.

![English Windows Desktop Delta launcher](docs/gui-en.png)

## Languages

Choose **简体中文**, **繁體中文**, **English**, **Русский** or **Français** in the launcher. The default follows the Windows display language. Changing languages updates the window and copyable connection prompt immediately and preserves the running server.

Native controls return their original text. For offline OCR, `capture_region` accepts `language` values `zh-CN`, `zh-TW`, `en`, `ru` and `fr`. The default `auto` uses the launcher language. Set it explicitly when reading an app in another language. Russian uses the bundled East Slavic recognition model. OCR returns text boxes and confidence scores.

## A Save As workflow

The client identifies its target window, reads the filename field and calls `act` to fill it. The action returns the field's readback and a new observation for clicking **Save**. An overwrite dialog can arrive with the result. The client can wait for the expected file hash to verify that the application finished writing.

| Task | Tools |
| --- | --- |
| Identify the foreground window and inspect native controls | `desktop_overview`, `inspect_window` |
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

To install just the native control and screenshot dependencies, use `pip install .`. A stdio MCP client can launch the environment's Python with `["-m", "desktop_core.mcp_server"]` or the release executable with `["--mcp"]`. The MCP host receives the desktop data it requests.

## Test and build

The example opens a synthetic Windows app and writes a temporary file. Keep **Desktop MCP save test** visible in the foreground. The visual path checks multilingual text entry, five OCR samples, cache reuse, a coordinate click, Save As, overwrite confirmation and the final SHA-256. Without `--url` the test uses stdio. Without `--visual` it starts at the native dialog.

```powershell
.\.venv\Scripts\python.exe -m examples.run_mcp_save_smoke --visual --url http://127.0.0.1:17867/mcp
.\.venv\Scripts\python.exe -m pip install ".[ocr,build]"
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm packaging/WindowsDesktopDelta.spec
```

The build creates `dist\WindowsDesktopDelta.exe`. Release builds use 64-bit Python 3.14 on Windows. The example prints the UTF-8 byte sizes of the baseline, unchanged delta and filename edit for its small control page. Those measurements cover only the control payload.

Released under Apache License 2.0. Dependency licenses and model notices accompany the executable. [License](LICENSE) · [Russian OCR attribution](desktop_core/ocr_models/NOTICE.md)
