# AGENTS.md

Desktop automation engine ("Playwright for Desktop"): Python library, MCP
server and CLI. Windows (UIA) and macOS (Accessibility API) providers are
implemented; the core is platform-independent.

## Commands

Core and MCP tests run on any platform. Use `venv\Scripts\` on Windows,
`venv/bin/` on POSIX. The `Makefile` assumes a POSIX venv; CI doesn't use it.

```bash
python -m venv venv
venv\Scripts\pip install -e ".[dev]"     # ruff, pyright, coverage, pytest

venv\Scripts\python -m unittest discover -t . -s tests -v   # NOT pytest
ruff check . && ruff format --check .
pyright                                   # blocking; needs ./venv
coverage run -m unittest discover -t . -s tests -v && coverage report
```

Single test: `venv\Scripts\python -m unittest tests.test_core.CoreTests.test_list_and_connect -v`

On non-Windows hosts run `pyright --pythonplatform Windows`; the default
reports `ctypes.windll`/`WINFUNCTYPE` errors that CI never sees.

## Architecture

- `core/`: `Desktop`/`Window` (desktop.py), `ElementHandle` (handle.py),
  batch validation and execution (batch.py; `Window.batch` is
  `run_batch`), `Locator` and `DEEP_MAX_*` (locator.py), `StateManager`,
  types, monitor geometry (monitors.py), keys (keys.py). desktop.py
  re-exports the moved public names. Never touches OS APIs.
- `providers/base.py`: `DesktopProvider` ABC, exceptions, `retry()`.
- `providers/_common.py`: what both providers share, no OS APIs:
  `SharedProvider` (node cache, `_locate` order, tree assembly, `hotkey`,
  `right_click`), `locate_result`, `type_lines`, `capture_screenshot`,
  `drag_points`, ancestry and timeouts. Fix shared behavior here, once.
- `providers/windows/`: UIA (comtypes) + SendInput. `_win32.py` (ctypes,
  DPI awareness at import), `_uia.py` (cache requests, props, walk),
  `provider.py`. Fails on import off Windows; always go through
  `create_provider()`.
- `providers/macos/`: Accessibility API (PyObjC) + CGEvent. `_frameworks.py`
  (the only PyObjC import), `_ax.py`, `_events.py`, `_keys.py` (pure),
  `provider.py`. Fails on import off macOS; always go through
  `create_provider()`.
- `mcp/server.py`: stdio server, 8 tools (3 window + observe/act/batch/wait/
  verify), one lazy global `Desktop`.
- `cli.py`: argparse CLI, entry point `python-computer-use`.

## Conventions & gotchas

- **Tests use `unittest`**, not pytest. `tests/test_windows_provider.py`
  drives real Notepad and is skipped off Windows.
  `tests/test_macos_provider.py` tests the macOS provider against fake PyObjC
  modules on every platform; `tests/test_macos_real.py` checks the real
  frameworks (symbols, constants, CGEvent shapes; no permission needed, no
  events posted) and is skipped off macOS. 49 skips on Linux.
  `tests/test_providers_common.py` covers `_common.py`.
- **Patching provider internals in tests**: patch the module where a name is
  looked up, not the package (`windows.provider._window_pid`,
  `_common.NODE_CACHE_MAX`); patching the package changes nothing. macOS
  tests use `tests/_macos_modules.py`, whose `patch()` patches every
  submodule holding the name.
- **Coverage gate 90%**, measuring core, MCP, `providers/_common.py` and
  `macos/_keys.py` (the other provider modules, `cli.py` and `__main__.py`
  are omitted). Don't lower it.
- **mcp v2**: `from mcp.server.mcpserver import MCPServer`; pinned `>=2.0,<3`.
- **mss>=10.2** for `mss.MSS` (`mss.mss()` is deprecated).
- **Coordinates** are virtual-desktop physical pixels (0,0 = primary
  top-left, negative left of it; process is Per-Monitor-V2 DPI aware). See
  `DesktopProvider.screenshot`.
- **Screenshots**: `screenshot()` = whole virtual desktop (mss `monitors[0]`,
  not `[1]`), `Window.screenshot()` = live window rect, region = any rect.
  `max_width`/`image_format`/`quality` control encoding; `rect` stays in
  desktop space, `scale` gives the ratio. MCP caps desktop/window captures
  at 1600px; regions stay native (crop to read text).
- **Monitor placement**: `Desktop.move_to_free_monitor` (used by
  `activate(prefer_free_monitor=True)` and MCP `activate_window`) moves a
  window off the terminal's monitor.
  - Optional capabilities: `list_monitors`, `move_window`,
    `terminal_window_id`, `restored_rect`. If unsupported, nothing moves.
  - Terminal lookup order: console window (owner for Windows Terminal), then
    ancestor-process windows, then the foreground window if it's a known
    host (`_TERMINAL_HOSTS`).
  - Windows already off the terminal's monitor, or on no monitor, stay put.
  - Sizing uses the restored rect: the live one is 160x28 at -32000 when
    minimized and monitor-sized when maximized.
  - A failed move is retried once, then reported as `monitor.moved=false`;
    activation still proceeds.
- **Element refs**: `observe()`/`find()` register elements in a snapshot;
  every action re-resolves the ref (`StaleRefError` if gone).
  - Provider-side COM node cache (`WindowsProvider._node_cache`): bounded
    LRU keyed by `(window_id, runtime_id)` — RuntimeId is unique only per
    UIA provider process, so the window scopes the key. Populated by
    `capture_tree` and by `_locate` results. A hit needs RuntimeId,
    identity (raw name may be empty, as in the walk) and a non-empty rect,
    read in one `BuildUpdatedCache`; actions (`for_action=True`) also need
    a parent walk back to the window root. Else FindAll/walk.
  - Optional `read_element`/`find_elements` (UIA FindAll) replace tree
    walks; `NotImplementedError` falls back to walking (`Desktop._fast`).
  - Among identical controls the original RuntimeId wins, else
    `AmbiguousElementError`. A truncated 8/500 walk retries at 20/3000
    (`DEEP_MAX_*`).
  - Tree-walk fallbacks include offscreen elements only for offscreen refs.
  - `parent_ref` searches read `get_children(limit=)` when the live parent
    keeps its RuntimeId; otherwise they walk and match the parent like a ref.
  - Register a batch of elements in ONE snapshot; history is bounded
    (count + age) and per-element snapshots evict it.
- **RuntimeId** comes from `GetRuntimeId()`; `CurrentRuntimeId` doesn't exist.
- **Click focus check**: `click_element` on an editable target verifies
  focus via optional `focus_contains` (ControlViewWalker parent walk, max
  64 levels); failure → `ok=false`, `None` → unverified. Also batch
  `verify: "focus"`, the batch `verify_focus` step (fails when focus is
  unknown) and MCP `verify check="focus"`.
- **UIA control-type ids** (`UIA_CONTROL_TYPE_NAMES`) must match the real
  ones (Edit 50004, ListItem 50007, Text 50020, Document 50030); a shift
  renames every role. MCP `find` defaults to 20/3000, deeper than `tree`.
- **Cached reads everywhere**: `capture_tree`, `read_element` and
  `get_children` use the UIA cache request. Uncached reads apply LabeledBy
  to every role, so identities stop matching. Focus queries use small
  cache requests (`_Uia.focus`, `parent_probe`); uncached reads are the
  fallback.
- **Resolve once per action**: `ElementHandle` actions take `resolved=`
  (the element the caller just read) instead of reading it again; the
  provider still re-locates the live control. With `read_element`,
  `Window._value_of` uses the read's value, no extra `get_value`.
- **Mouse `method`**: `"input"` (default, SendInput, moves the cursor) or
  `"message"` (PostMessage, which Chromium/WPF ignore silently). SendInput
  needs `MOUSEEVENTF_ABSMOVE` (includes VIRTUALDESK, else only the primary
  monitor is reachable); pixel mapping is `core.monitors.input_axis`. Drags
  cap at 25 intermediate moves. Posted coordinates use `pack_point`
  (negative-safe) and `PostMessageW` has typed argtypes.
- **Image coordinates**: MCP `act coordinate_space="image"` and batch
  mouse steps with `coordinate_space="image"` need the `image_id` every
  screenshot (observe or batch) returns; the last 16 are kept (`_images`)
  and mapped via `Screenshot.to_desktop` (shared `_resolve_image_coords`).
  Batch conversion is MCP-only (`_convert_image_steps`, before the run);
  the server adds `desktop_coordinates` to step results, core never sees it.
- **`click_element` fallback** (no pattern) clicks the live rect center
  only if that point belongs to the target window or a dialog it owns.
- **Outline**: `observe(format="outline", interactive_only=...)` renders
  `core/outline.py`; filtered elements are still registered in the snapshot.
- **Text input**: `type_text` sends `\n` as Enter and `\t` as Tab, 20ms
  between lines, and returns the text actually typed (it drops a list
  marker the editor auto-inserted, `strip_auto_list_marker`).
  `type_text_with_readback` compares the focused value before/after and
  retries up to 3×150ms only for "unchanged"/"missing". MCP reports the
  focused control under `delivered_to`.
- **MCP threading**: all tools run on one worker thread with COM as STA
  (`_serialized`); parallel calls queue. New tools need `@_serialized`.
  A cancelled call sets `Desktop.cancel_event`; polling waits use
  `Desktop._pause` and batches check it per step (`OperationCancelled`).
- **Errors**: `core/errors.py` maps exceptions to stable codes and hints.
  MCP errors read `[code] Type: message Next: hint`; batch steps carry
  `error_code`. CLI exit codes: 1 check failed/timeout, 2 bad arguments,
  3 not found, 4 other, 130 interrupted.
  `OutcomeUnknownError` (`outcome_unknown`): a pattern action raised after
  being issued (Windows: `_issue` wraps every pattern call), or raw input
  failed after part of it was sent (partial SendInput; `_common`'s
  `send_in_order` / `input_already_sent` for multi-send sequences); never
  retried or degraded, the caller must observe first.
- **Tool descriptions** are short contracts; usage guidance lives in
  `_TOOL_INSTRUCTIONS` and SKILL.md.
- **Window listings** serialize the `WindowInfo` already returned; re-reading
  fails if a window closes mid-call.
- **Batch locators** are validated up front: an object with at least one of
  role/name/automation_id. `wait_for_element` requires one. Also up front:
  `$name` must be an earlier step's `as`, `ref` excludes `locator`/
  `parent_ref`, numbers must be finite (`_is_num`).
- **`act` element actions** wait the same way (`Window.await_actionable`,
  `timeout`); MCP `find` returns `{snapshot_id, count, truncated,
  elements}`; `verify` uses `Window.check`, which adds `actual` on failure.
- **Batch element steps** wait for an existing, enabled target
  (`_actionable`, `auto_wait` / per-step `timeout`) and scroll offscreen
  targets into view. `optional` failures are `optional_failed`; a step
  over `step_timeout` that succeeded only gets a `warning`. Value types are
  checked up front (`_STEP_VALUE_CHECKS`); steps not run come back `skipped`
  with a `reason`. `focus_policy`: activate (default) / require / ignore
  (window-level; the `verify_focus=` option is its legacy alias, unrelated
  to the control-level `verify_focus` step).
- **Batch `when` / `scroll_until`**: `when` (`{"exists": locator,
  "timeout"}` or `"$name"`) runs before the step; unmet means `skipped`
  with `condition_not_met`. Unmet must mean absent: search errors or a
  capped search fail the step. The guard registers no snapshot. A `$name`
  (`_CAPTURE_KEYS`) whose step was skipped or `optional_failed` skips its
  dependents (`capture_unavailable`); `_GUARD_SKIPS` don't count as "not
  run" in `recovery_hint`. No else/loops on purpose. `scroll_until`
  wheel-scrolls `container` (default the window) until the locator
  matches, `max_scrolls`, `timeout`, or the list end (two scrolls with
  pixels and tree unchanged). It drops the batch capture cache, follows
  the focus policy and is view-only (not in `_BATCH_SIDE_EFFECT_ACTIONS`).
- **Batch side effects**: every step result carries `has_side_effects`,
  true when a mutating action (`_BATCH_SIDE_EFFECT_ACTIONS`) was dispatched,
  raised `outcome_unknown`, or was raw input that failed after sending
  began (`_input_sent`; argument errors excluded), so it may have changed
  the UI. A failed, aborted or invalid batch, or one where a non-successful
  step has side effects (`needs_recovery_hint`), also carries
  `recovery_hint`: the first failure, the uncertain steps, and how many
  side-effecting steps completed. Never replay those blindly.
- **MCP payloads**: compact JSON, empty element fields dropped (`_slim`);
  dict payloads and batch steps carry `elapsed_ms` (`@_timed`).
- **CI** runs lint and pyright on `windows-latest`; tests, the wheel smoke
  test and pip-audit run on `windows-latest` and `macos-latest`. The wheel
  smoke test runs from a neutral directory so the source tree doesn't shadow
  the wheel.
- **pip-audit** is strict; accept unfixable CVEs in
  `.pip-audit-known-vulnerabilities` (one ID per line).
- **Release**: publishing a GitHub release runs `release.yml` → PyPI.
- Python >= 3.11; ruff line-length 100, formatter owns line length.
- macOS provider uses the Accessibility API (AX) via PyObjC
  (`ApplicationServices`, `AppKit`, `Quartz`).
