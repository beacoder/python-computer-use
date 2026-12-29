# Changelog

## Unreleased

### Breaking changes

- **Removed the batch option `verify_focus`** (library and MCP): use
  `focus_policy` (`verify_focus=False` was `focus_policy="ignore"`,
  `True` was the default `"activate"`). `Window.batch` now defaults
  `focus_policy` to `"activate"` and rejects `None`; MCP still accepts
  null. The batch `verify_focus` step, which checks control focus, is
  unaffected.

### Added

- **Batch `when` guard**: `{"exists": locator, "timeout"}` or `"$name"`;
  an unmet guard skips the step (`condition_not_met`). Steps using a
  `$name` from a skipped or `optional_failed` step are skipped
  (`capture_unavailable`).
- **Batch `scroll_until` step** for virtualized lists.
- **Batch `verify_focus` step**: keyboard focus is on the target control.

### Fixed

- A batch step that captures with `as` but does not succeed (for example
  a failed `verify`) no longer leaves its capture usable.
- Failed `verify_*` steps carry `error_code` when the target couldn't be
  read, and their `recovery_hint` says checks change nothing.

## 0.0.1.0

### Breaking changes

- **Mouse actions use real input by default.** `click`, `double_click`,
  `right_click`, `scroll` and `drag` take `method`: `"input"` (default,
  SendInput, moves the cursor) or `"message"` (the old PostMessage path,
  ignored by Chromium/WPF). `"message"` no longer falls back to real input.
  `DesktopProvider` mouse methods gained the `method` parameter.
- **MCP `observe mode='find'` returns an object**:
  `{snapshot_id, count, truncated, elements}` instead of a bare list.
- **Element actions wait for their target.** `act` (`timeout`, 5s) and
  batch (`auto_wait`, 5s; per step `timeout`) wait for a disabled target to
  become enabled and fail with `disabled` instead of acting; offscreen
  targets are scrolled into view first. Pass `0` for the old behavior.
- **New batch status `optional_failed`** for failed steps marked
  `optional: true`; it does not count as a failure.
- **A batch step that succeeds but exceeds `step_timeout`** now gets a
  `warning` instead of being marked failed.
- **`coordinate_space="image"` requires `image_id`**, returned with every
  screenshot (observe and batch). An `image_id` without
  `coordinate_space="image"` is now an error instead of being ignored.
- **Batch validates value types up front** (coordinates, `keys`, text,
  timeouts, budgets, enums, duplicate `as` names); a bad step fails the
  whole batch before anything runs.
- **`on_error="stop"` returns every step**: steps not run are `skipped`
  with `reason` (`previous_step_failed` or `batch_timeout`), as with `abort`.
- **MCP batch screenshot steps** carry the same `image` metadata as observe
  (`image_id`, `width`, `height`, `mime_type`, `scale`, `source`) instead of
  top-level `image_id`/`rect`/`mime_type`/`scale`.
- **New batch `focus_policy`**: `activate` (default), `require` (never
  steals focus), `ignore`; `verify_focus` still works as before.
- **MCP `act` raw input** reports `verification: {performed: false}`; `ok`
  means dispatched, not verified.
- Batch element steps' `auto_wait` now also stops at `batch_timeout`.
- Batch input steps blocked by focus report `error_code` `not_foreground`
  (was `provider_error`), raised as the new `NotForegroundError`.
- **Error text format**: MCP errors read `[code] Type: message Next: hint`;
  window lookups raise `WindowNotFoundError` (an `ElementNotFoundError`).
- **CLI exit codes**: 1 check failed/timeout, 2 bad arguments, 3 not found,
  4 other error, 130 interrupted; errors print one line instead of a traceback.

### Added

- `observe(format="outline", interactive_only=...)`: compact text tree.
- `scroll_into_view` element action (UIA ScrollItemPattern, verified).
- `act coordinate_space="image"` for clicks in screenshot pixels.
- MCP batch mouse steps accept `coordinate_space="image"` + `image_id`;
  step results report `desktop_coordinates`.
- Stable error codes (`core/errors.py`) on MCP errors and batch steps.
- `verify` (tool and batch checks) reports `actual` on failure.
- Batch `observe` steps accept `format`, `interactive_only` and the tree budget.
- MCP cancellation: a cancelled call stops at its next poll or batch step.
- `restored_rect` provider capability for monitor placement.
- Windows provider: bounded cache of live UIA nodes for faster re-location.
- **macOS provider** (`providers/macos/`): Accessibility API (AX) tree
  capture, element actions (AXPress/AXValue/AXExpanded), CGEvent input,
  screenshots, monitors and window placement. Requires `pyobjc` and
  Accessibility permission. Coordinates are in points, not physical pixels.
- Providers are packages (`providers/windows/`, `providers/macos/`); what
  both do the same way (node cache, re-locate, typing, screenshots, drag
  path) lives once in `providers/_common.py`. Imports of `WindowsProvider`
  and `MacOSProvider` are unchanged.

### Fixed

- `wait_for_window_closed` (and MCP `wait` for a closed window) no longer
  reports a window closed after one failed read. Only "not found" counts;
  other provider errors keep polling, and the wait returns False if they last
  until the timeout.
- Batch steps with a non-string `action` fail validation instead of
  raising `TypeError`.
- Minimized/maximized windows keep their normal size when moved off the
  terminal's monitor.
- MCP tool calls run on one worker thread with COM initialized, so parallel
  calls no longer interleave input or share UIA objects across threads.
- `list_windows` no longer fails when a window closes mid-call.
- Batch rejects empty or malformed locators before running anything.
- SendInput absolute moves reach every monitor (`MOUSEEVENTF_VIRTUALDESK`).
- Long PostMessage drags no longer sleep once per pixel.
- `get_children` refs match on re-locate (cached property reads).
- Posted mouse messages keep negative coordinates intact.
- Offscreen refs resolve on providers without `read_element`.
- `click_element` without a click pattern refuses when another window covers
  the target point.
- Outline text cannot inject fake element lines.
- `wait condition='window'/'window_closed'` honor `interval`.
- 64-bit window handles are no longer truncated by `WindowFromPoint`.
- A desktop that cannot start reports `[unavailable]` instead of an opaque error.
- Typing a list item no longer drops its marker when the field's last line
  is an existing item; only a bare auto-inserted marker counts.
- A closed window's `window_id` no longer points at a new window that reuses
  its HWND (ids are bound to HWND + process).
- The UIA type library copy is refreshed after a Windows update, and loading
  it no longer changes the process's working directory.
- `wait_for_stable` treats a failing first read as "not yet"; `wait_for_element`
  fails at once when the window closes and names the last error on timeout.
