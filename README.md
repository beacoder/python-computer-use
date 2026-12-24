<div align="center">

# python-computer-use

**A "Playwright for Desktop"** — discover apps, read their UIs, locate controls, act, verify.

[![CI](https://github.com/beacoder/python-computer-use/actions/workflows/ci.yml/badge.svg)](https://github.com/beacoder/python-computer-use/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/python-computer-use.svg)](https://pypi.org/project/python-computer-use/)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![PyPI Downloads](https://static.pepy.tech/personalized-badge/python-computer-use?period=total&units=INTERNATIONAL_SYSTEM&left_color=BLACK&right_color=GREEN&left_text=downloads)](https://pepy.tech/projects/python-computer-use)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

</div>

One core, three faces:

| Face | Use it for |
|---|---|
| **Library** — `from python_computer_use import Desktop` | Script desktop automation in Python |
| **MCP server** — 8 tools on stdio | Let agents (python-agent-harness, Claude Code, ...) drive the desktop |
| **CLI** — `python-computer-use ...` | Manual debugging: windows, UI tree, screenshots, input |

Generic by design: it drives *any* app through the same API (it doesn't know what Excel "means"). Windows (UIA) and macOS (AX).

## Install

```bash
pip install python-computer-use
```

Requires Python 3.11+ and a Windows or macOS desktop. The platform backend
installs automatically: `comtypes` (UIA) on Windows, `pyobjc` (Accessibility
API) on macOS. The core API and tests import anywhere.

On macOS, grant Accessibility permission in System Settings → Privacy &
Security → Accessibility to the app hosting Python (Terminal, iTerm, VS Code,
...). Without it the provider refuses to start.

## Quick start

```python
from python_computer_use import Desktop

desktop = Desktop()
window = desktop.connect("Notepad")  # by title substring
window.find(role="button", name="Save").click()  # locate + act
shot = desktop.screenshot()  # full screen image
```

```bash
python-computer-use windows                  # list visible windows
python-computer-use observe "Notepad"        # dump accessibility tree
python-computer-use find "Notepad" --role button --name Save
python-computer-use element "Notepad" set --role edit --set "hello"
python-computer-use verify "Notepad" value --role edit --expected "hello"
python-computer-use screenshot -o shot.png
python-computer-use click 100 200            # raw input fallback
python-computer-use key "ctrl+s"
```

## MCP configuration

The server speaks MCP over **stdio**. Launch it with `python-computer-use mcp`.

**Claude Desktop / Claude Code** (`claude_desktop_config.json` or `mcpServers`):

```json
{
  "mcpServers": {
    "python-computer-use": {
      "command": "python-computer-use",
      "args": ["mcp"]
    }
  }
}
```

If the launcher isn't on PATH, point `command` at the venv script explicitly:

```json
{
  "mcpServers": {
    "python-computer-use": {
      "command": "D:\\workspace\\ai\\venv\\Scripts\\python-computer-use.exe",
      "args": ["mcp"]
    }
  }
}
```

**python-agent-harness** (`%APPDATA%\python-agent-harness\config.json`; needs the harness's `[mcp]` extra):

```json
{
  "mcp": {
    "servers": {
      "python-computer-use": {
        "command": "python-computer-use",
        "args": ["mcp"]
      }
    }
  }
}
```

> The client host (Claude, the harness) must run on the same machine as the target apps: Windows or macOS.

Tools: **windows** (`list_windows`, `get_active_window`, `activate_window`) · **`observe`** (tree / find / children / info / screenshots) · **`act`** (element actions and raw input) · **`batch`** (known multi-step sequences) · **`wait`** · **`verify`**. `mode` / `action` / `condition` / `check` are schema enums; a call missing a parameter its mode needs fails with an error naming the missing parameters.

## How it works

- **Accessibility-first**: UI Automation (Windows) or the Accessibility API (macOS) for discovery and actions; raw coordinates + typing as fallback for self-drawn UIs.
- **Snapshot + ref lifecycle**: `observe()` returns elements with refs; every action re-checks its ref and raises `StaleRefError` if the UI changed — never retry a stale ref, re-observe. The Windows provider keeps a cache of live UIA nodes, so re-checking a ref is usually one cross-process call, and actions also confirm the node is still in the window.
- **Compact trees**: `observe(format="outline")` returns one text line per element (`button "Save" [e12] aid=FileSave`), about 4x smaller than JSON; `interactive_only=true` hides non-actionable elements.
- **Errors you can act on**: MCP errors read `[code] Type: message Next: hint` (`stale_ref`, `ambiguous`, `not_foreground`, `timeout`, `unavailable`, ...); batch steps carry `error_code`; the CLI prints one line and exits 1 (check failed/timeout), 2 (bad arguments), 3 (not found) or 4 (other).
- **Waiting built in**: element actions in `act` and `batch` wait for a disabled target to become enabled (`timeout` / `auto_wait`, 5s) and scroll offscreen targets into view; batch steps can be `optional`.
- **Mouse delivery**: raw mouse actions use real input by default (`method="input"`, moves the cursor, works in every app); `method="message"` posts window messages and leaves the cursor alone, but Chromium/WPF ignore them.
- **Verify, don't assume**: `verify_value` / `verify_state` / `verify_visible` confirm your action landed; `type_text` reads the focused control's value back after typing and reports a mismatch, and every input response names the focused control (`delivered_to.focused`) so "typed into the wrong box" is visible immediately.
- **Multi-monitor aware**: on multi-monitor hosts `activate_window` moves the controlled window off the monitor the terminal runs on (maximize state preserved, `prefer_free_monitor=false` to opt out) so you can watch the automation; the result reports what happened under `monitor`. The terminal is found via the console window, the process ancestry, or — when a launcher cut that chain — a foreground terminal/IDE host; if it cannot be identified, nothing moves.
- **Multi-line typing**: `type_text("a\nb")` presses Enter between lines (`\t` presses Tab) instead of dropping the newline; for text areas that expose a value pattern prefer `set_value`, which is one call and read back verbatim.
- **Provider-independent core**: `Desktop`/`Window`/`ElementHandle` never touch OS APIs; new platforms implement `DesktopProvider`.
- **Screenshots over MCP as images**, not base64 text; `max_width` / `image_format` / `quality` control the encoded size (the MCP `observe` tool caps desktop/window captures at 1600px wide, regions stay native). Each screenshot returns an `image_id`; `act` and batch mouse steps with `coordinate_space="image"` and that id take pixels as seen in the image, even when downscaled.

## License

MIT — see [LICENSE](LICENSE).
