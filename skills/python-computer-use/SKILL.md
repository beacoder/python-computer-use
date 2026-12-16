---
name: python-computer-use
description: 'Expert-level Windows desktop automation using the python-computer-use MCP server. Use for driving native apps and desktop UIs: inspecting accessibility trees, acting on UI elements, executing multi-step action sequences, waiting for UI conditions, and verifying results.'
license: MIT
---

# Python Computer Use Agent

## Overview

A specialized skill for controlling a live Windows desktop through the
`python-computer-use` MCP server. It can discover apps, read their UI
accessibility (UIA) trees, locate controls, act on them, and verify the
result — a "Playwright for Desktop" workflow. Prefer element-based tools
(refs from `observe`) over raw coordinate input whenever possible.

## Tool Surface (8 tools)

### Window Management (3 tools)

- `list_windows`: See every visible top-level window (ids, titles, process).
- `get_active_window`: The current foreground window.
- `activate_window`: Focus a window by `window_id` — do this before
  element work so the app can settle. Self-verifying: returns
  `{ok, active, attempts, foreground}` — `ok=false` means the window did
  NOT become foreground (the provider escalates and retries, and requires
  focus to stay put briefly); `foreground` names the window that really
  has focus (snap assist / launcher / another app).

### Agent-Facing Tools (5 tools)

- `observe`: Inspect the current UI. The primary observation tool.
  Modes:
  - `mode='tree'` (default): Pruned accessibility tree. Returns
    `snapshot_id` and elements with **refs**.
  - `mode='find'`: Find elements by `role`/`name`/`automation_id`. Uses a
    deeper default budget than `mode='tree'` (max_depth 20 / max_elements
    3000) because browser pages put their fields far below the window
    chrome; pass `max_depth`/`max_elements` to go further. Text fields are
    UIA role `edit` (textarea/input), some editors `document`.
  - `mode='children'`: Direct children of an element by ref.
  - `mode='info'`: Details for a single ref.
  - `mode='screenshot'`: Full virtual desktop (all monitors).
  - `mode='screenshot_window'`: A specific window's on-screen rect.
  - `mode='screenshot_region'`: Arbitrary screen region.
  - Image options for all three: `max_width` (downscale cap; default 1600
    for desktop/window, 0 = native for region), `image_format`
    (`png` default / `jpeg` for photo-heavy pages), `quality` (JPEG).
    Results carry a `{image: {width, height, mime_type, scale, source}}`
    block; click coordinates remain in source (virtual-desktop) space.
- `act`: Perform a single atomic action. Use for uncertain interactions
  where you need to verify each step. Actions:
  - Element: `click_element`, `set_value`, `get_value`, `toggle`,
    `select`, `expand`, `collapse` (require `window_id` + `ref`).
  - Input: `type_text`, `keypress`, `hotkey`, `click`, `double_click`,
    `right_click`, `scroll`, `drag` (operate on focused window).
    `type_text` accepts multi-line text (`\n` = Enter, `\t` = Tab), so a
    whole markdown body is one call. Its response carries `delivered_to`
    with the **focused control** (role/name/automation_id + value preview)
    and, when that control exposes a value, a `verification` readback —
    the typed lines must appear in the field or `ok` is false. Every `act`
    response carries `elapsed_ms`.
- `batch`: Execute a sequence of known UI actions in one call. Use when
  the target elements and action sequence are already understood. Do not
  use it to explore an unfamiliar UI. Features:
  - Actions: element (`click_element`, `set_value`, `get_value`, `toggle`,
    `select`, `expand`, `collapse` — require `ref` or `locator`), input
    (`type_text`, `keypress`, `hotkey`, `click`, `double_click`,
    `right_click`, `scroll`, `drag`), inline `wait_for_*` steps
    (self-verifying: on timeout the step is marked `failed`), plus
    `screenshot`, `observe`, and `verify_value`/`verify_state`/
    `verify_visible` steps.
  - Per-step `verify` (value/state/visible) on element actions;
    batch-level `auto_verify` (default false) runs the same readback
    verification as `act` on element actions without explicit `verify`.
  - Dynamic refs: a step may declare `as: 'name'` to capture the element
    it produced (element actions and `wait_for_element` only); later
    steps reference it as `ref: '$name'` — for UI created mid-batch
    (e.g. dialogs opened by an earlier step) in ONE call.
  - Batch-level params: `verify_focus` (default true — input steps fail
    unless the target window is foreground, since SendInput goes to
    whatever has focus) and `capture_reuse` (default true — one tree
    walk serves all step re-locations).
  - `on_error` strategy: stop (default) / continue / abort.
- `wait`: Wait for a UI condition. Conditions: `element`, `hidden`,
  `enabled`, `state`, `state_change`, `value`, `stable`, `active`,
  `window`, `window_closed`. All accept `timeout` and `interval`.
- `verify`: Check expected UI state. Checks: `value`, `state`, `visible`.
  Returns `{verified: bool}`.

## Operating Protocol

Follow this loop for every task:

### 1. Observe

Use `observe` to inspect the current window, controls, and their state.
Use `observe` with `mode='screenshot'` when you need to see visual layout
that the accessibility tree doesn't capture.

### 2. Plan

Decide which elements to interact with and what success looks like.
Identify element refs from the observation.

### 3. Act

Use `act` for single atomic actions when the UI is uncertain or you need
to verify each step. Use `batch` for predictable multi-step sequences
where the target elements and action order are already known. Do not put
speculative actions into a batch.

### 4. Verify

Use `verify` to check the actual UI state after an action, not just
whether the tool returned successfully. For example, after clicking Save,
verify the document title changed or a success indicator appeared.

### 5. Recover

If verification fails or the UI is unexpected, read the error text first
and act on its cause — `Unknown window_id` → re-run `list_windows`;
`StaleRefError` → re-run `observe`; `not found within the search cap` →
narrow the search with `mode='find'`/`mode='children'`. Then observe
again and revise your plan. Do not blindly repeat failed actions.

## When to Use Atomic vs Batch

| Situation | Preferred approach |
|---|---|
| Exploring an unfamiliar application | `observe`, then `act` (one step at a time) |
| Clicking an uncertain control | `act` (single action, then `verify`) |
| Typing into a known focused field | `batch` (`type_text` + `keypress`) |
| Repeating predictable operations | `batch` |
| Dialog appears mid-sequence | `batch` with an inline `wait_for_element` step + `as`/`$name` |
| Waiting for a dynamic dialog | `wait` |
| Checking whether an operation succeeded | `verify` |
| Unexpected UI state | `observe` again |

## Workflow Patterns

### Pattern A: Element-First (default)

Refs are the unit of interaction — always obtain them before acting.

```markdown
1. `list_windows` to find the app; `activate_window` to focus it.
2. `observe` (mode='tree' or mode='find') to get refs.
3. `act` with click_element / set_value / toggle / ... .
4. `verify` to confirm the result.
```

### Pattern B: App Changed Under You (stale refs)

Refs are re-validated against a fresh tree on every action; when the UI
re-rendered, they go stale (`StaleRefError`).

```markdown
1. On a stale-ref error, do NOT retry the old ref.
2. Re-run `observe` to get fresh refs.
3. Retry the action with the new ref.
```

### Pattern C: Slow or Modal UI

Dialogs, file pickers, and loading screens appear after an action.

```markdown
1. Trigger the action (e.g. `act` action='click_element' on "File > Open").
2. `wait` condition='element' for the expected dialog (with timeout).
3. Continue acting on the returned element's ref.
```

If the trigger and the follow-up actions are already known, prefer ONE
`batch` call with an inline `wait_for_element` step (capture with
`as: 'name'`, act via `ref: '$name'`) instead of alternating `act`/`wait`.

### Pattern D: Unobservable UI

Owner-drawn controls may expose nothing useful in the tree.

```markdown
1. `observe` mode='screenshot' to see the actual pixels.
2. Estimate coordinates from the window rect and screenshot. Screenshots
   and `act` clicks share the same physical-pixel coordinate system — no
   DPI conversion needed.
3. `act` action='click' / 'type_text' / 'keypress' at coordinates.
4. `observe` mode='screenshot' again to verify the effect.
```

Screenshot sizing: desktop/window captures are capped at 1600px wide by
default. To read small UI text, do NOT raise the cap — crop the area with
`mode='screenshot_region'` (regions are unscaled by default), which is
both sharper and cheaper.

### Pattern E: Multi-Step Sequence (batch)

When the full sequence is known:

```markdown
1. `observe` to get refs for all target elements.
2. `batch` with steps: set_value, keypress, click_element, and inline
   `wait_for_element` steps for dialogs that appear mid-sequence.
3. Check per-step `status` and `verification` in the result.
4. If any step failed, `observe` and recover.
```

Ref rules in a `batch`:

- Element refs from `observe` MUST come from the SAME snapshot. Refs
  from an older snapshot may have been evicted and will fail mid-batch,
  which is hard to diagnose.
- For UI created mid-batch (dialogs, dynamic panes), do NOT reuse an
  old ref: capture it with `as: 'name'` on the step that produces the
  UI (or on an inline `wait_for_element` step), then reference it as
  `ref: '$name'` in later steps.
- Element actions also accept a `locator` (role/name/automation_id)
  to resolve the element at execution time instead of a pre-computed
  ref.

### Pattern F: Browsers (Chrome/Edge/web apps)

UIA trees of browsers are heavy and incomplete: `mode='find'` can miss
visible controls on small budgets, trees often come back `truncated: true`,
and dynamic DOM changes stale refs fast.

For form fields, prefer the element path — `observe` (mode='find' with
`role='edit'` or the field's `automation_id`, raising `max_depth` /
`max_elements` if nothing comes back), then `set_value` + `verify_value`:
no keystrokes, no autocomplete interference, no IME involvement, and a
readback proves the value landed. `set_value` works on Chrome textareas
and inputs; contenteditable editors expose no value pattern and need
typing.

Prefer the keyboard path for navigation and for editors without a value
pattern:

```markdown
1. `act` action='hotkey' (ctrl+t / ctrl+l) to reach the address bar.
2. `act` action='type_text' the URL, then action='keypress' enter.
3. `wait` condition='stable', then use screenshots for visual state.
```

After a type_text, check `delivered_to.focused` — it names the field the
text actually went to; a mismatch is the cheapest way to catch "typed the
URL into the page's search box".

Use `observe` mode='tree' only as a fallback for browser content, and
interact with web pages through keyboard shortcuts or URLs whenever
possible.

## Best Practices

- **Window before element**: `activate_window` first; some apps only build
  their accessibility tree when focused.
- **Observe > screenshot**: use `observe` mode='tree' for logic;
  `observe` mode='screenshot' for visual confirmation and coordinate work.
- **Verify every write**: after `set_value`/`toggle`, confirm with
  `verify` rather than trusting `{"ok": true}`. For text fields prefer
  `set_value` over `type_text` whenever the element has the `value`
  pattern; for free-form editors type line-by-line text in ONE call.
- **Batch related steps**: use `batch` for multi-step form filling — one
  round trip, per-step results; add inline `wait_for_element` steps for
  dialogs that appear mid-sequence, and `verify` (or batch-level
  `auto_verify`) after every write action.
- **Fresh refs after navigation**: any UI transition can invalidate refs;
  re-observe rather than caching them across steps.
- **`truncated: true` means partial**: the tree hit `max_elements`,
  `max_depth` or its time budget — don't treat it as the full UI; raise
  the caps or drill down with `mode='children'`/`mode='find'`.
- **Respect the user's desktop**: this drives the REAL machine. Never close
  apps, discard documents, or click destructive buttons without the user's
  explicit instruction.
