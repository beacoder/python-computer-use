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
| **MCP server** — 29 tools on stdio | Let agents (python-agent-harness, Claude Code, ...) drive the desktop |
| **CLI** — `python-computer-use ...` | Manual debugging: windows, UI tree, screenshots, input |

Generic by design: it drives *any* app through the same API (it doesn't know what Excel "means"). Windows today (UIA); macOS/Linux planned.

## Install

```bash
pip install python-computer-use          # core (any OS)
pip install "python-computer-use[windows]"  # + comtypes, to actually drive Windows
```

Requires Python 3.11+ and a Windows desktop for real automation; the core API and tests import anywhere.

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

**python-agent-harness** (`~/.config/python-agent-harness/config.json`):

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

> Windows only: the client host (Claude, the harness) must run on the same Windows machine as the target apps.

Tool groups: **windows** (`list_windows`, `get_active_window`, `activate_window`, `get_window_info`) · **accessibility** (`observe`, `find_elements`, `get_children`, `get_element_info`) · **element actions** (`click_element`, `set_value`, `get_value`, `toggle_element`, `select_element`, `expand_element`, `collapse_element`, `batch`) · **wait/verify** (`wait_for_element`, `verify_value`, `verify_state`, `verify_visible`) · **vision/input** (`screenshot`, `click`, `right_click`, `double_click`, `type_text`, `keypress`, `hotkey`, `scroll`, `drag`).

## How it works

- **Accessibility-first**: UI Automation for discovery and actions; raw coordinates + typing as fallback for self-drawn UIs.
- **Snapshot + ref lifecycle**: `observe()` returns elements with refs; every action re-resolves its ref against a fresh tree and raises `StaleRefError` if the UI changed — never retry a stale ref, re-observe.
- **Verify, don't assume**: `verify_value` / `verify_state` / `verify_visible` confirm your action landed; `type_text` reads the focused control's value back after typing and reports a mismatch, and every input response names the focused control (`delivered_to.focused`) so "typed into the wrong box" is visible immediately.
- **Multi-line typing**: `type_text("a\nb")` presses Enter between lines (`\t` presses Tab) instead of dropping the newline; for text areas that expose a value pattern prefer `set_value`, which is one call and read back verbatim.
- **Provider-independent core**: `Desktop`/`Window`/`ElementHandle` never touch OS APIs; new platforms implement `DesktopProvider`.
- **Screenshots over MCP as images**, not base64 text; `max_width` / `image_format` / `quality` control the encoded size (the MCP `observe` tool caps desktop/window captures at 1600px wide, regions stay native).

## Roadmap

- [x] Windows provider: windows, input, screenshots, full UIA element actions, wait/verify, batch, MCP + CLI
- [ ] OCR & template matching
- [ ] macOS (AX) and Linux (AT-SPI) providers

## License

MIT — see [LICENSE](LICENSE).
