# AGENTS.md

Desktop automation engine ("Playwright for Desktop"): Python library + MCP
server + CLI. Windows is the only implemented provider; core logic is
platform-independent.

## Commands

The product targets Windows, but the core + MCP tests run on any platform.
Use the venv layout of your platform (`venv\Scripts\` on Windows,
`venv/bin/` on POSIX). The `Makefile` hardcodes `BIN := bin`, so it only
works with a POSIX venv — CI does not use it.

```bash
python -m venv venv
venv\Scripts\pip install -e ".[dev]"           # POSIX: venv/bin/pip
                                               # dev = ruff/pyright/coverage/pytest

venv\Scripts\python -m unittest discover -t . -s tests -v   # NOT pytest
ruff check . && ruff format --check .
pyright                                                     # blocking gate
coverage run -m unittest discover -t . -s tests -v && coverage report
```

Run a single test:
`venv\Scripts\python -m unittest tests.test_core.CoreTests.test_list_and_connect -v`

`pyright` reads `venvPath = "."` / `venv = "venv"` from pyproject, so the
venv must exist at `./venv` or it cannot resolve imports.

## Architecture

- `python_computer_use/core/` — platform-independent: `Desktop`/`Window`/
  `ElementHandle` (desktop.py), `Locator`, `StateManager`, data types,
  monitor placement (monitors.py: pure geometry — `monitor_for`,
  `placement`, `monitor_away_from`), key names/chord parsing (keys.py).
  Never touches OS APIs.
- `python_computer_use/providers/base.py` — `DesktopProvider` ABC + exceptions
  (`ProviderError`, `ElementNotFoundError`, `StaleRefError`, `WaitTimeout`)
  + `retry()` helper. New platforms implement this ABC.
- `python_computer_use/providers/windows.py` — the only real provider (UIA via
  comtypes + SendInput). Imports `ctypes.WinDLL` at module scope, so it
  raises `AttributeError` on import on non-Windows hosts — never import it
  unconditionally; go through `create_provider()`.
- `python_computer_use/mcp/server.py` — stdio MCP server, 8 tools (3 window
  management + 5 agent-facing: observe/act/batch/wait/verify), one lazily
  created global `Desktop`.
- `python_computer_use/cli.py` — argparse CLI, entry point `python-computer-use`.

## Conventions & gotchas

- **Tests use stdlib `unittest`**, not pytest (pytest is in dev deps but CI
  and the `Makefile` both run `unittest discover`).
  `tests/test_windows_provider.py` is `@unittest.skipUnless(IS_WINDOWS, ...)`
  — it drives a real Notepad window, so it is skipped on non-Windows
  (11 skips on Linux).
- **Coverage gate is 90%** (`fail_under` in pyproject) and deliberately
  omits `providers/windows.py`, `cli.py`, `__main__.py` — the gate measures
  core + MCP only. Don't lower it to make a change pass.
- **mcp is v2**: import `from mcp.server.mcpserver import MCPServer` (not the
  v1 `mcp.server.Server` API). Constraint is `mcp>=2.0,<3`.
- **mss>=10.2** is required for the `mss.MSS` class; the old `mss.mss()`
  factory is deprecated.
- **Screenshot semantics**: `screenshot()` = entire virtual desktop (mss
  `monitors[0]`, NOT `monitors[1]` which is only the primary monitor),
  `Window.screenshot()` = the window's live rect, `screenshot_region(rect)`
  = arbitrary region. All coordinates are virtual-desktop space (0,0 =
  primary monitor top-left; negative for left monitors) in physical pixels
  (process is Per-Monitor-V2 DPI aware). See the docstring on
  `DesktopProvider.screenshot` for the canonical convention.
  Optional `max_width` (0 = native), `image_format` (`png`|`jpeg`) and
  `quality` control the encoded image; `Screenshot.scale` reports the ratio
  and `Screenshot.rect` stays in virtual-desktop space. The MCP `observe`
  tool caps full-desktop/window captures at 1600px wide by default and
  leaves `screenshot_region` unscaled (crop, don't downscale, to read text).
- **Multi-monitor placement**: `Desktop.move_to_free_monitor(window_id)`
  (called from `Window.activate(prefer_free_monitor=True)` and the MCP
  `activate_window` tool) moves a window off the monitor the terminal is on
  so the user can watch the automation. Optional provider capabilities
  `list_monitors` / `move_window` / `terminal_window_id` (implemented by the
  Windows provider only; base defaults raise NotImplementedError / None and
  the core treats that as "no relocation"). Terminal detection order:
  console window (GetConsoleWindow → owner for Windows Terminal's
  PseudoConsoleWindow), ancestor-process windows (terminal window class >
  nearest ancestor > largest), then the foreground window if its process is
  a known terminal/IDE host (`_TERMINAL_HOSTS`). A window the user already
  placed on a monitor without the terminal is never moved; a refused or
  not-landing move is retried once, then reported as `monitor.moved=false`
  while activation still proceeds.
- **Element ref lifecycle**: `observe()`/`find()` register elements in a
  `StateManager` snapshot; every `ElementHandle` action re-resolves the ref
  and raises `StaleRefError` if gone. Providers may implement the optional
  `read_element` / `find_elements` (Windows: UIA FindAll inside the target
  process); the core uses them instead of tree walks and falls back to
  walking when they raise `NotImplementedError` (`Desktop._fast`).
  Otherwise resolution walks a fresh tree. Among identical
  controls the original RuntimeId wins (otherwise `AmbiguousElementError`);
  when the default 8/500 walk is truncated, resolution retries at the
  find-level 20/3000 budget (`DEEP_MAX_*`). Batched elements
  (e.g. from `get_children`) must be registered in ONE snapshot, not one per
  element (the snapshot history is bounded, so per-element snapshots evict
  useful history fast). Ref lookup is O(1) via a ref index; snapshots expire
  automatically (age + count) on every `new_snapshot`.
- **Click focus verification**: `verified_element_action("click_element")`
  on an editable target (value pattern) checks via the optional provider
  capability `focus_contains(element)` (Windows: `GetFocusedElement` +
  RawViewWalker parent walk comparing `GetRuntimeId()`, capped at 64
  levels) that keyboard focus landed on the element or a descendant — a
  click that fails to transfer focus is `ok=false` instead of a silent
  false success. `None` from the provider = "unverified" (ok stays true,
  `performed: false`). Batch steps can request the same check with
  `verify: "focus"` (click_element only), and the MCP `verify` tool
  supports `check="focus"`. NOTE: UIA nodes expose RuntimeId via
  `GetRuntimeId()`, NOT `CurrentRuntimeId` (that attribute does not exist;
  `_element_props` used to read it inside a suppress and silently stored
  empty runtime ids for uncached nodes).
- **UIA control-type table must match the real ids** (`providers/windows.py:
  UIA_CONTROL_TYPE_NAMES` — Edit = 50004, ListItem = 50007, Text = 50020,
  Document = 50030, ...); a shifted entry renames every role an agent
  filters on. `find()`/`find_all()` take `max_depth`/`max_elements` (MCP
  `observe mode='find'` defaults to 20/3000 — deeper than `mode='tree'`)
  because browser pages bury their fields below the window chrome.
- **Text input**: `type_text` maps `\n` to Enter and `\t` to Tab (never rely
  on `KEYEVENTF_UNICODE` for control characters) and paces lines 20ms. It
  returns the text ACTUALLY typed: the Windows provider detects markdown
  list auto-continuation (Enter on a `- item` line inserts a fresh `- `)
  via `focused_control()` and strips the typed line's own marker
  (`core.desktop.strip_auto_list_marker`), so readback compares against the
  adapted text. `Desktop.type_text_with_readback()` compares the focused
  control's value before/after when it has a value pattern and retries the
  after-read up to 3×150ms when the only complaint is "unchanged"/"missing"
  (UIA CurrentValue lags the last keystroke); real failures (focus moved,
  control gone) are not retried. `DesktopProvider.focused_control()` is an
  optional (non-abstract) capability; `focus_snapshot()` folds it in as
  `focused` and the MCP `act`/`batch` responses report it under `delivered_to`.
- **MCP payloads** are compact JSON; empty optional element fields are
  dropped (`_slim` in `mcp/server.py`).
- **MCP timing**: every dict-shaped tool payload (and batch step) carries
  `elapsed_ms` via the `@_timed` decorator in `mcp/server.py`; list-shaped
  payloads are left untouched.
- **CI runs on `windows-latest`** for all jobs (lint, typecheck, tests,
  wheel build, pip-audit). The wheel smoke test installs the built wheel in a
  clean venv and runs from a neutral directory so the source tree doesn't
  shadow it.
- **pip-audit** is strict; if you need to accept an unfixable CVE, create
  `.pip-audit-known-vulnerabilities` (one ID per line, `#` comments) — CI
  reads it if present.
- **Release** is automated: publishing a GitHub release triggers
  `release.yml` which builds and publishes to PyPI.
- Python >= 3.11; ruff line-length 100, E501 ignored (formatter owns it).
- macOS/Linux providers are Phase 5 — `create_provider()` raises
  `ProviderError` for them; don't advertise them in classifiers.
