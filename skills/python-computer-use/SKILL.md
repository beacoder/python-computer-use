---
name: python-computer-use
description: 'Expert-level Windows desktop automation using the python-computer-use MCP server. Use for driving native apps and desktop UIs: listing and focusing windows, reading accessibility trees, locating and acting on UI elements, typing and hotkeys, taking screenshots, and verifying UI state.'
license: MIT
---

# Python Computer Use Agent

## Overview

A specialized skill for controlling a live Windows desktop through the
`python-computer-use` MCP server. It can discover apps, read their UI
accessibility (UIA) trees, locate controls, act on them, and verify the
result — a "Playwright for Desktop" workflow. Prefer element-based tools
(refs from `observe`/`find_elements`) over raw coordinate input whenever
possible.

## When to Use

Use this skill when:

- **App Discovery**: Listing visible windows, finding the foreground app,
  focusing a window by id.
- **UI Inspection**: Dumping an app's accessibility tree or locating
  controls by role/name/automation_id.
- **UI Interaction**: Clicking buttons, filling text fields, toggling
  checkboxes, selecting list items, expanding menus — by element ref.
- **Raw Input**: Clicking at coordinates, typing text, pressing keys or
  chords, scrolling, dragging (for self-drawn UIs with no useful tree).
- **Verification**: Checking an element's value, state, or visibility after
  acting on it.

## Tool Categories

### 1. Window Management

- `list_windows`: See every visible top-level window (ids, titles, process).
- `get_active_window`: The current foreground window.
- `activate_window`: Focus a window by `window_id` — do this before
  element work so the app can settle.
- `get_window_info`: Rect/title/process details for one window.

### 2. Discovery & Inspection (refs come from here)

- `observe`: Pruned accessibility tree of a window. Returns a
  `snapshot_id` and elements, each with a **ref** used by action tools.
- `find_elements`: Locate elements by `role` / `name` /
  `automation_id` without dumping the whole tree.
- `get_children`: One level of an element's children — cheaper than a full
  `observe` for menus and list views.
- `get_element_info`: Details for a single ref.

### 3. Element Actions (all take a `ref`)

- `click_element`: Click a located element.
- `set_value`: Set an editable element's value.
- `get_value`: Read an editable element's current value.
- `toggle_element`: Flip a checkbox/radio.
- `select_element`: Pick a list/tree item.
- `expand_element` / `collapse_element`: Menus, tree nodes, combos.
- `batch`: Several element steps in one call, with optional per-step
  verify. Step failures don't abort the batch.

### 4. Wait & Verify

- `wait_for_element`: Block until a locator appears (menus, dialogs,
  slow-loading apps). Always prefer this to fixed sleeps.
- `verify_value` / `verify_state` / `verify_visible`: Assert the result of
  your action instead of assuming it worked.

### 5. Raw Input & Vision (fallbacks, not defaults)

- `screenshot`: Full screen or region, returned as an image. Use it to see
  what the user sees; use `observe` for logic.
- `click` / `right_click` / `double_click`: Absolute screen coordinates.
- `type_text`: Type into the focused control.
- `keypress`: One key or chord, e.g. `"ctrl+s"`, `"alt+f4"`.
- `hotkey`: Several keys together, e.g. `["ctrl", "shift", "s"]`.
- `scroll`: Wheel at a position (`dy>0` scrolls up).
- `drag`: Drag from one point to another.

## Workflow Patterns

### Pattern A: Element-First (default)

Refs are the unit of interaction — always obtain them before acting.

```markdown
1. `list_windows` to find the app; `activate_window` to focus it.
2. `observe` (or `find_elements` when you know the locator) to get refs.
3. Act with `click_element` / `set_value` / `toggle_element` / ... .
4. `verify_value` / `verify_state` / `verify_visible` to confirm.
```

### Pattern B: App Changed Under You (stale refs)

Refs are re-validated against a fresh tree on every action; when the UI
re-rendered, they go stale (`StaleRefError`).

```markdown
1. On a stale-ref error, do NOT retry the old ref.
2. Re-run `observe` (or `find_elements`) to get fresh refs.
3. Retry the action with the new ref.
```

### Pattern C: Slow or Modal UI

Dialogs, file pickers, and loading screens appear after an action.

```markdown
1. Trigger the action (e.g. `click_element` on "File > Open").
2. `wait_for_element` for the expected dialog/control (with timeout).
3. Continue acting on the returned element's ref.
```

### Pattern D: Unobservable UI

Owner-drawn controls may expose nothing useful in the tree.

```markdown
1. `screenshot` to see the actual pixels.
2. Estimate coordinates from the window rect and screenshot.
3. `click` / `type_text` / `keypress` at coordinates, then `screenshot`
   again to verify the effect.
```

## Best Practices

- **Window before element**: `activate_window` first; some apps only build
  their accessibility tree when focused.
- **Observe > screenshot**: use `observe`/`find_elements` for logic;
  `screenshot` for visual confirmation and coordinate work.
- **Verify every write**: after `set_value`/`toggle_element`, confirm with
  `verify_value`/`verify_state` rather than trusting `{"ok": true}`.
- **Batch related steps**: use `batch` for multi-step form filling — one
  round trip, per-step results.
- **Fresh refs after navigation**: any UI transition can invalidate refs;
  re-observe rather than caching them across steps.
- **Respect the user's desktop**: this drives the REAL machine. Never close
  apps, discard documents, or click destructive buttons without the user's
  explicit instruction.
