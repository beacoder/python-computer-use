<div align="center">

# python-computer-use

Lightweight, cross-platform Desktop Automation Engine: a "Playwright for
Desktop" — discover apps, understand UIs, locate controls, act, and verify.

[![CI](https://github.com/beacoder/python-computer-use/actions/workflows/ci.yml/badge.svg)](https://github.com/beacoder/python-computer-use/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/python-computer-use.svg)](https://pypi.org/project/python-computer-use/)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![PyPI Downloads](https://static.pepy.tech/personalized-badge/python-computer-use?period=total&units=INTERNATIONAL_SYSTEM&left_color=BLACK&right_color=GREEN&left_text=downloads)](https://pepy.tech/projects/python-computer-use)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

</div>

Three faces, one core:

- **Python library** — `from python_computer_use import Desktop`
- **MCP server** — 29 tools for agents (python-agent-harness, Claude Code, ...)
- **CLI** — manual debugging: windows, UI tree, screenshots, input

## Scope

This is a **generic** desktop automation engine, not an application
framework. It knows how to drive *any* app through the same API; it does not
know what Excel or Blender *mean*.

Three layers, deliberately kept separate (names below are the Python API;
the MCP server exposes the same operations as tools):

1. **Generic desktop operations** — `Desktop.click`, `double_click`,
   `right_click`, `type_text`, `press_key`, `hotkey`, `scroll`, `drag`,
   `screenshot`, `list_windows`, `get_active_window`, `connect`; plus
   `Window.observe`, `find`, `find_all`, `wait_until`. App-agnostic; no
   knowledge of what is on screen.
2. **UI element operations** — on `ElementHandle`: `click`, `set_value`,
   `get_value`, `toggle`, `select`, `expand`, `collapse`, `children`, and the
   `element` property for details. Still generic, but availability depends on
   what the app exposes through UI Automation. A custom-rendered canvas may
   expose nothing; Excel's ribbon exposes a lot.
3. **Application-specific operations** — *out of scope here.* Reading Excel
   cells via `openpyxl` or editing Word via `python-docx` is direct document
   manipulation, not computer use: faster and more reliable than clicking.
   Reach for GUI automation only when no API exists or the GUI interaction
   itself is the point. Such integrations belong in separate packages (or
   MCP tools) built on top of this one.

The intended split with an agent harness: the harness decides *what* to do;
`python-computer-use` provides the *ability* to do it on the desktop.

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
python -m venv venv
venv\Scripts\pip install -e ".[dev,windows]"
```

```python
from python_computer_use import Desktop

desktop = Desktop()
window = desktop.connect("Notepad")
window.find(role="button", name="Save").click()
shot = desktop.screenshot()
```

## CLI

```bash
python-computer-use windows                 # list visible windows
python-computer-use active                  # foreground window
python-computer-use observe "Notepad"       # dump accessibility tree
python-computer-use find "Notepad" --role button --name Save
python-computer-use element "Notepad" click --role button --name Save
python-computer-use element "Notepad" value --role edit
python-computer-use element "Notepad" set --role edit --set "hello"
python-computer-use element "Notepad" toggle --role checkbox --name Word wrap
python-computer-use element "Notepad" children --role window
python-computer-use wait "Notepad" --role button --name Save --timeout 5
python-computer-use verify "Notepad" value --role edit --expected "hello"
python-computer-use verify "Notepad" state --role checkbox --name Word wrap --expected unchecked
python-computer-use screenshot -o shot.png
python-computer-use click 100 200
python-computer-use right-click 100 200
python-computer-use type "hello"
python-computer-use key "ctrl+s"
python-computer-use hotkey ctrl shift s
python-computer-use mcp                     # run MCP server on stdio
```

## MCP

Stdio server exposing: windows (`list_windows`, `get_active_window`,
`activate_window`, `get_window_info`), accessibility (`observe`,
`find_elements`, `click_element`, `set_value`, `get_value`,
`toggle_element`, `select_element`, `expand_element`, `collapse_element`,
`get_children`, `get_element_info`), wait/verify (`wait_for_element`,
`verify_value`, `verify_state`, `verify_visible`, `batch`), vision/input
(`screenshot`, `click`, `right_click`, `double_click`, `type_text`,
`keypress`, `hotkey`, `scroll`, `drag`).

## Roadmap

- [x] Phase 1: windows, input, screenshot, MCP server, CLI (Windows)
- [x] Phase 2: full UIA tree quality (patterns, names, states, values),
  element actions (invoke/toggle/select/expand/collapse, get_value)
- [x] Phase 3: wait_until/batch actions, retry, verification helpers
- [ ] Phase 4: OCR, template matching, multi-monitor polish
- [ ] Phase 5: macOS (AX), Linux (AT-SPI) providers

Windows is the first target; `providers/windows.py` requires
`pip install comtypes` and a Windows host. Core logic and tests run
anywhere.
