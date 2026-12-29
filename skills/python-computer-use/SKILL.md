---
name: python-computer-use
description: 'Windows and macOS desktop automation through the python-computer-use MCP server. Use to drive native apps and desktop UIs: inspect accessibility trees and screenshots, act on controls, run multi-step batches, wait for UI conditions, and verify results.'
license: MIT
---

# Python Computer Use

Drive Windows and macOS apps through the accessibility tree (UI Automation
on Windows, the Accessibility API on macOS) and screenshots. On macOS the
host app needs Accessibility permission, or every tool fails `unavailable`.

Prefer element actions (refs or locators) when the accessibility tree exposes the required controls. Use screenshots when visual appearance, layout, spatial relationships, or information unavailable in the tree matters. Use coordinates when interaction requires visual targeting.

## Core loop

**Observe → Act → Verify → Recover.**

- Observe only when you need UI information; reuse refs while
  their snapshot is valid. Re-observe when the UI changes or a
  ref goes stale.
- Plan the sequence before acting. Batch known sequences and
  independent steps; use `act` when a step's outcome decides the next one.
- `ok: true` means the action ran and its built-in check (if any) passed, not that the task succeeded. Check outcomes that matter.
- On failure, read the error and the current state before retrying.

## Tools

### Windows

- `list_windows`: visible top-level windows (`window_id`, title,
  process, rect, `is_active`). Other tools take the `window_id`.
- `get_active_window`: the foreground window (receives keyboard input).
- `activate_window`: focus a window before keyboard or mouse input.
  `ok=false` means focus did not land; `foreground` names the window
  that has it.

### observe

Use the tree (`find` to locate, `tree` to read) for controls; use a
screenshot for appearance, layout, or anything the tree doesn't expose.
Combine them when both matter.

- `tree` (default): pruned tree (depth 8, 500 elements) with
  `snapshot_id` and element refs. `truncated: true` means part of the
  UI was not walked: use `find`. Pass `format="outline"` for one text
  line per element (about 4x smaller) and `interactive_only=true` to keep
  only actionable controls. Snapshot records are the UI at
  observation time.
- `find`: `{snapshot_id, count, truncated, elements}` matching `role` /
  `name` / `automation_id` (exact match) across the whole window, up to
  `max_elements` (3000). `truncated: true` means matches may be missing.
  Much cheaper than `tree`: use it to locate controls.
- `children`: direct children of `ref`. `info`: the stored record for
  `ref` (not re-read).
- Element fields that are empty (`automation_id`, `value`, `states`,
  `patterns`, `help_text`, `parent_ref`, `offscreen: false`) are omitted.
- `screenshot` (whole desktop), `screenshot_window`, `screenshot_region`
  (`left`/`top`/`width`/`height`). Desktop and window shots are capped at
  1600px wide; regions stay at full resolution, so crop to read small
  text. `image_format` `png`/`jpeg`, `quality`.
- Coordinates are physical screen pixels on Windows and points on macOS
  (negative left of the primary monitor). To click what you see in a
  screenshot, pass its image pixels with `coordinate_space="image"` and
  the screenshot's `image_id` (from its metadata); the response reports
  the `desktop_coordinates` it used.

### act

One action per call. Element actions need `window_id` + `ref`; they wait
up to `timeout` (5s) for a disabled target and scroll offscreen ones into
view:

| Action | Built-in check (`ok=false` if it fails) |
|---|---|
| `set_value` | value read back equals `value` |
| `toggle` | toggle state changed |
| `select` / `expand` / `collapse` | element reports selected / expanded / collapsed |
| `scroll_into_view` | element is no longer offscreen |
| `click_element` | editable field: focus landed in it; otherwise none (`performed: false`): verify the effect yourself |
| `get_value` | returns `value` |

Input actions go to the focused window: `type_text`, `keypress`
(`enter`, `backspace`, `ctrl+s`, `ctrl++`, `win+d`, `f5`, `num5`, ...;
on macOS use `cmd+s`, `cmd+l`; `win` is Command),
`hotkey` (`keys` list), `click` / `double_click` / `right_click` (`x`, `y`),
`scroll` (`x`, `y`, `dy` > 0 up), `drag` (`start_x`/`start_y` →
`end_x`/`end_y`).

- Pass `window_id` to refuse input unless that window, or a dialog it
  owns, is in front.
- Every input response names the receiving window and control
  (`delivered_to`) and reports a focus steal (`focus_changed_to`).
- `type_text` reads the focused control back when it exposes a value:
  every typed line must appear in the changed text. `\n` = Enter,
  `\t` = Tab. Markdown list continuation is handled (no `- - item`).
- Other input actions have no check beyond focus. Mouse actions use
  real input by default (`method="input"`, moves the cursor);
  `method="message"` keeps the cursor still, but many apps ignore it.

### batch

The main speed lever: one call instead of one per step. `steps` is a
JSON array:

```json
[
  {"action": "set_value", "locator": {"automation_id": "edtTitle"},
   "value": "Q3 report", "verify": "value", "expected": "Q3 report"},
  {"action": "click_element", "locator": {"role": "button", "name": "Save"}},
  {"action": "click_element", "locator": {"role": "button", "name": "OK"}, "as": "ok"},
  {"action": "wait_for_hidden", "ref": "$ok"}
]
```

- **Steps.** Every `act` action, `wait_for_element` / `_hidden` /
  `_enabled` / `_state` / `_state_change` / `_value` / `_stable` /
  `_active`, `verify_value` / `_state` / `_visible` / `_focus`,
  `screenshot`, `observe`, `scroll_until`. Unknown step keys fail
  validation, so nothing runs.
- **Targeting.** `ref`, or a `locator` (`role` / `name` /
  `automation_id`, exact and unique) resolved when the step runs.
  Locators need no prior `observe` and keep working after re-renders.
  Element steps wait for their target to exist and be enabled
  (`auto_wait`, 5s; per step `timeout`) and scroll it into view, so a
  `wait_for_element` before them is rarely needed.
  For UI that appears mid-batch, name it with `as` (element actions,
  `wait_for_element`, `scroll_until`) and use `ref: "$name"` later.
- **Check each effect in the batch.** `set_value` + `verify: "value"`;
  `click_element` + a wait for its effect. `type_text` steps read back
  like `act`. A failed check stops the batch before later steps run on
  the wrong state. `auto_verify: true` gives every element action the
  `act` check. Before `type_text` after focus moved by keyboard (`tab`,
  a dialog's default field), add `verify_focus` on the field you expect.
- **Step options.**
  - `verify` on element actions, `wait_for_element` and `scroll_until`:
    `value` / `state` / `visible`, with the value or state name in
    `expected`; `focus` on `click_element`.
  - `timeout` / `interval` on waits; `settle` on `wait_for_stable`.
  - `id`: echoed in the result.
  - `optional: true`: a failure becomes `optional_failed` and the batch
    goes on.
  - `when`: for UI that only sometimes appears. `{"exists": locator,
    "timeout": 0.5}` (its own timeout, not the step's) or `"$name"`. If
    unmet, the step is `skipped` (`condition_not_met`), not failed.
    Steps using a `$name` from a skipped or `optional_failed` step are
    skipped too (`capture_unavailable`). A guard that can't decide
    (search errors, `search_cap`) fails the step.
  - `format: "outline"` / `interactive_only` on `observe`.
- **Long lists.** `scroll_until` scrolls until `locator` matches, for
  virtualized lists whose far rows don't exist yet:
  `{"action": "scroll_until", "container": "e12", "locator": {"role":
  "listitem", "name": "Invoice 0412"}, "as": "row"}`. `container`: the
  list's ref (default: the window); `dy` (-3 = down; 0 if only `dx`),
  `max_scrolls` (20), `settle` (0.2s), `timeout` (10s). At the list end
  it fails `not_found` (`end_reached`); at `max_scrolls` `not_found`;
  at its timeout `timeout`; `search_cap` if the search was cut off.
  The view moves even on failure: take x/y from a fresh screenshot.
- **Batch options.**
  - `step_timeout` (10s), `batch_timeout` (60s; raise for long batches).
    Both are soft: waits are cut to the time left and later steps are
    skipped (`batch_timeout`), but a running action is not interrupted,
    so a batch can run somewhat past the limit. `step_timeout` also caps
    each step's own `timeout`: raise it for waits or `scroll_until`
    longer than 10s. Hitting `batch_timeout` gives status `aborted`.
  - `on_error`: `stop` (default), `abort` (status `aborted`), or
    `continue` (only for independent steps). Steps not run come back
    `skipped` with a `reason`.
- **Focus.** With `focus_policy="activate"` (default), input steps go to the
  batch window or a dialog it owns (Save As, a message box); otherwise
  the window is activated once, and the step fails if focus still isn't
  there. `focus_policy="require"` fails without activating (don't steal
  focus); `"ignore"` skips the check. `delivered_to` names the receiving
  window and control. This checks the window, not the focused control
  (that is the `verify_focus` step).
- **Image coordinates.** Mouse steps take `coordinate_space: "image"` +
  `image_id` like `act`. The image must come from an earlier call, not a
  `screenshot` step in the same batch.
- **Finish with what you need next**: a `verify_*` step or `screenshot`
  of the batch window (image block after the JSON; the step has `image_index` and the same
  `image` metadata as `observe`). Avoid `observe` steps on large trees.
- **On failure** (`status` `failed` / `aborted`): read `recovery_hint`,
  then re-observe and resume. A step with `has_side_effects: true` may
  have changed the UI, even if it failed: confirm its effect before
  running it again, and never blindly re-run a send, submit or delete.

### wait / verify

- `wait` polls until the condition holds or `timeout` (10s) expires:
  `element` (role/name/automation_id, searches like `find`; returns the
  element), `hidden`, `enabled`, `state` (`state`), `state_change`
  (`from_state` → `to_state`), `value` (`expected`), `stable`
  (`settle`), `active`, `window` (`title` substring), `window_closed`.
  `false` means the condition was not met; on timeout `element` fails
  and `window` returns `error`.
- `verify` checks once: `value` (`expected`), `state` (`state`),
  `visible`, `focus` (keyboard focus on `ref` or inside it) → `verified`. `false` also when the element is gone:
  re-observe to tell the two apart.

## Patterns

**Refs** reuse cached accessibility references from their snapshot instead
of re-walking the tree. They go stale when the element is removed
or the UI changes: re-observe and use fresh refs. Use `locator`
steps for elements that come and go.

**Clicking by coordinates** (owner-drawn UI, nothing usable in the tree):
1. Prefer the tree: if `find` returns the control, use `click_element`
   or the center of its `rect`.
2. Otherwise, for small or closely spaced targets, take a
   `screenshot_region` around the target; full shots are downscaled.
3. Find the target's edges and its neighbors; click well inside it,
   near the center, away from adjacent controls, using that region's
   `image_id` with `coordinate_space="image"`.
4. If you still can't tell the target from its neighbors, don't guess:
   capture a tighter region or look for it in the tree.
5. Afterwards, screenshot the region or `verify` to confirm the result.

**Offscreen elements** (`offscreen: true`): `scroll_into_view` first;
if the element has no scroll support, `scroll` its container.

**Repetitive tasks** (N similar forms): do the first iteration with
`act` / `observe` / `verify` to learn each control's `automation_id` or
name. Then run each later iteration as ONE batch of `locator` steps
ending in a check: one call per iteration instead of one per step. Use
one iteration per batch when it submits or sends, so a failure stops
after one item.

**Browsers** (Chrome/Edge): trees are deep and change often.

- Form fields: `find` (`role='edit'` or `automation_id`) → `set_value`
  + `verify_value`: no keystrokes, no autocomplete interference.
  Contenteditable editors have no value pattern: use `type_text`.
- Navigation: `keypress` `ctrl+l` → `type_text` URL → `keypress` `enter` →
  `wait condition='stable'`. Check `delivered_to.focused` to catch
  typing into the wrong box.
- Re-observe after navigation; old refs point at the previous page.

## Recovery and safety

Errors start with a code (`[stale_ref] ...`, batch steps: `error_code`)
and end with `Next:`, the suggested recovery.

- `unknown_window` → `list_windows`.
- `stale_ref` → re-observe; never retry the old ref.
- `ambiguous` → several identical controls: re-observe and use the ref
  of the one you mean, or add `automation_id` to the locator.
- `search_cap` → the search was cut off, so the element may exist. On
  an action by ref: use the keyboard, or `click` at the center of its
  `rect`. On a `when` guard or `scroll_until`: narrow the locator.
- `not_foreground` → read `foreground`, re-activate the target.
- `outcome_unknown` → the action was issued but errored on return, so it may
  have happened: observe first; never repeat it blindly.
- `unavailable` → no desktop automation on this host: stop and report it.
- Non-idempotent actions (send, submit, delete, purchase): confirm
  whether it already happened before trying again.
- Never close apps, discard documents or click destructive buttons
  without explicit instruction.

## Completion

Before reporting success, confirm the requested outcome exists (the
saved file, the sent message, the changed setting), not just that the
last click returned `ok`. Report unresolved failures honestly.
