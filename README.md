# python-computer-use

Lightweight, cross-platform Desktop Automation Engine: a "Playwright for
Desktop" — discover apps, understand UIs, locate controls, act, and verify.

Three faces, one core:

- **Python library** — `from computer_use import Desktop`
- **MCP server** — 15 tools for agents (python-agent-harness, Claude Code, ...)
- **CLI** — manual debugging: windows, UI tree, screenshots, input

## Design

- **Accessibility-first**: UIA (Windows) for control discovery and actions;
  coordinate/vision fallback for self-drawn UIs.
- **Provider-independent core**: `Desktop`/`Window`/`ElementHandle` never
  touch OS APIs; backends implement `DesktopProvider`.
- **Snapshot + ref lifecycle**: `observe()` returns a pruned tree with refs;
  every element action re-resolves the ref by identity against a fresh tree
  and raises `StaleRefError` if the control is gone.
- **Screenshots as images**, not base64 text, over MCP.

## Quick start

```bash
python3 -m venv venv
./venv/bin/pip install -e ".[dev]"        # add [windows] on Windows
```

```python
from computer_use import Desktop

desktop = Desktop()
window = desktop.connect("Excel")
window.find(role="button", name="Save").click()
shot = desktop.screenshot()
```

## CLI

```bash
computer-use windows                 # list visible windows
computer-use active                  # foreground window
computer-use observe "Notepad"       # dump accessibility tree
computer-use find "Excel" --role button --name Save
computer-use screenshot -o shot.png
computer-use click 100 200
computer-use type "hello"
computer-use key "ctrl+s"
computer-use mcp                     # run MCP server on stdio
```

## MCP

Stdio server exposing: windows (`list_windows`, `get_active_window`,
`activate_window`, `get_window_info`), accessibility (`observe`,
`find_elements`, `click_element`, `set_value`, `get_element_info`),
vision/input (`screenshot`, `click`, `type_text`, `keypress`, `scroll`,
`drag`).

## Roadmap

- [x] Phase 1: windows, input, screenshot, MCP server, CLI (Windows)
- [ ] Phase 2: full UIA tree quality (patterns, names), element actions
- [ ] Phase 3: wait_until/batch actions, retry, verification helpers
- [ ] Phase 4: OCR, template matching, multi-monitor polish
- [ ] Phase 5: macOS (AX), Linux (AT-SPI) providers

Windows is the first target; `providers/windows.py` requires
`pip install comtypes` and a Windows host. Core logic and tests run
anywhere.
