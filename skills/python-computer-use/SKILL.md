---
name: python-computer-use
description: 'Expert-level Windows desktop automation using the python-computer-use MCP server. Use for driving native apps and desktop UIs: inspecting accessibility trees, acting on UI elements, executing multi-step action sequences, waiting for UI conditions, and verifying results.'
license: MIT
---

# Python Computer Use Agent

"Playwright for Desktop": discover apps, read their UIA accessibility
trees, act on controls, verify results. Prefer element-based tools (refs
from `observe`) over raw coordinate input.

## Core loop

**Observe → Plan → Act → Verify → Recover.**

- `observe` first (tree for logic, screenshot for visual layout).
- `act` for uncertain single steps; `batch` for known multi-step
  sequences — never put speculative actions in a batch.
- Verify important state changes, not every individual action.
  Prefer built-in readback and lightweight verification over
  unnecessary observations or screenshots.
- Verify actual task outcomes after writes, not just `ok: true`.
- On failure, inspect the error and current state before recovering.
  Never blindly repeat a failed action.
- The MCP server handles execution and deterministic verification;
  the agent handles intent, decisions, recovery, and task-level success.

## Tools (8)

### Window management

- `list_windows`: all visible top-level windows (id, title, process).
- `get_active_window`: current foreground window.
- `activate_window`: focus a window before element work. Self-verifying:
  `ok=false` means focus did NOT land; `foreground` names the window
  that really has focus (snap assist, another app).

### observe

Primary observation tool. Modes:

- `tree` (default): pruned accessibility tree; returns `snapshot_id`
  and element **refs**.
- `find`: by `role`/`name`/`automation_id`; deeper default budget
  (max_depth 20 / max_elements 3000) because browser pages bury fields
  below window chrome; raise the caps to go further.
- `children`: direct children of a ref. `info`: details for one ref.
- `screenshot`: full virtual desktop. `screenshot_window`: a window's
  live rect. `screenshot_region`: arbitrary region.
- Image options: `max_width` (default 1600 for desktop/window, 0 =
  native for region), `image_format` (`png`/`jpeg`), `quality`.
- Prefer `find` or `children` over repeatedly fetching the full tree.
  Use screenshots only when visual information is needed.

### act

Single atomic action; self-verifying.

- Element (need `window_id` + `ref`): `click_element`, `set_value`,
  `get_value`, `toggle`, `select`, `expand`, `collapse`.
- Input (focused window; optional `window_id` verifies the target):
  `type_text`, `keypress`, `hotkey`, `click`, `double_click`,
  `right_click`, `scroll`, `drag`.
- `type_text`: multi-line in one call (`\n` = Enter, `\t` = Tab).
  Response carries `delivered_to` (the focused control that actually
  received input) and, when it exposes a value, a readback — typed
  lines must appear or `ok` is false. Readback retries 3×150ms on a
  lagging UIA value only; real failures (focus moved, control gone) are
  not retried. Markdown list auto-continuation is handled: if the
  editor inserts `- ` after Enter, the typed line's own marker is
  dropped (no `- - item`), and readback compares against the text
  actually typed.
- Every response carries `elapsed_ms`.

### batch

Known sequences in one call — do not use it to explore.

- Steps: all `act` actions (element steps take `ref` or a `locator`
  resolved at execution time), inline `wait_for_*` (self-verifying:
  timeout marks the step `failed`), plus `screenshot`, `observe`,
  `verify_value`/`verify_state`/`verify_visible` (`verified: false`
  marks the step `verification_failed`). `type_text` steps accept
  multi-line text. `screenshot` steps (1600px cap by default) return
  image blocks after the JSON; the step carries `image_index`.
- Per-step `verify` (value/state/visible); batch-level `auto_verify`
  (default false) runs `act`-style readback on element actions.
- Dynamic refs: a step declares `as: 'name'` (element actions and
  `wait_for_element` only); later steps use `ref: '$name'` — for UI
  created mid-batch (dialogs) in ONE call.
- `verify_focus` (default true — input steps fail unless the target
  window is foreground), `capture_reuse` (default true — one tree walk
  serves all step re-locations), `on_error`: stop (default) / continue /
  abort.
- Keep batches focused on one known workflow. Use `continue` only when
  later steps are independent and safe to execute after a failure.

### wait / verify

- `wait` conditions: `element`, `hidden`, `enabled`, `state`,
  `state_change`, `value`, `stable`, `active`, `window`,
  `window_closed`; all accept `timeout`/`interval`. `element` searches
  as deep as `observe mode='find'`.
- `verify` checks: `value`, `state`, `visible` → `{verified: bool}`.
- Use the cheapest reliable verification. A successful action does
  not necessarily mean the intended application state was reached.

## act vs batch

| Situation | Use |
|---|---|
| Unfamiliar app / uncertain control | `observe`, then `act` + `verify` |
| Known multi-step sequence, form filling | `batch` (one round trip, per-step results) |
| Dialog appears mid-sequence | `batch` with inline `wait_for_element` + `as`/`$name` |
| Waiting for a dynamic dialog | `wait` |
| Unexpected UI state | `observe` again |

## Patterns

**Stale refs** — refs are re-validated against a fresh tree on every
action; a re-render makes them stale. Re-`observe`, never retry the old
ref. In a `batch`, all element refs MUST come from the SAME snapshot
(older ones may be evicted mid-batch).

**Modal / slow UI** — trigger the action, then `wait condition='element'`
for the dialog. If the follow-up is already known, prefer ONE `batch`
with an inline `wait_for_element` step over alternating `act`/`wait`.

**Unobservable (owner-drawn) UI** — `observe mode='screenshot'`,
estimate coordinates from the window rect, `act` at coordinates,
screenshot again to verify. Screenshots and clicks share the same
physical-pixel coordinate system — no DPI conversion. To read small
text, crop with `screenshot_region` (unscaled) instead of raising the
width cap.

**Repetitive tasks** — once you recognize a repeating UI pattern
(e.g. submitting N similar forms), complete the FIRST iteration with
`act`/`observe`/`verify` to learn the flow and coordinates. Once it
succeeds, batch ALL subsequent iterations: each = ONE `batch` call
with the known steps (coordinate-based `click` steps, `type_text`,
inline `wait_for_stable`), changing only the variable input. This cuts
N×12 round-trips to 1 + N.

**Browsers (Chrome/Edge/web)** — UIA trees are heavy and incomplete:
`find` can miss controls on small budgets, trees come back
`truncated: true`, DOM changes stale refs fast.

- Form fields: element path — `observe mode='find'` (`role='edit'` or
  `automation_id`, raise caps if empty) → `set_value` +
  `verify_value`: no keystrokes, no autocomplete/IME interference,
  readback proves it landed. Works on Chrome inputs/textareas;
  contenteditable editors expose no value pattern and need
  `type_text` (safe for whole multi-line markdown bodies — list
  auto-continuation handled).
- Navigation: keyboard path — `hotkey` (ctrl+t / ctrl+l) →
  `type_text` URL → `keypress` enter → `wait condition='stable'`.
- After `type_text`, check `delivered_to.focused` — the cheapest way
  to catch "typed the URL into the page's search box".
- Fresh refs after navigation — re-observe, don't cache.

## Recovery and safety

- `Unknown window_id` → `list_windows`.
- `StaleRefError` → re-`observe`; never retry the old ref.
- `not found within the search cap` → `mode='find'` / `'children'`,
  or raise the caps.
- Focus mismatch → inspect `foreground` and reactivate the target.
- Timeout or ambiguous result → inspect current state before retrying.
- For non-idempotent actions (send, submit, delete, purchase, etc.),
  establish whether the action already happened before attempting it
  again. Never blindly repeat an operation because its response failed.
- Never close apps, discard documents, or click destructive buttons
  without explicit instruction.

## Completion

Before reporting success, check that the requested outcome actually
exists. For example, after saving a document, verify the saved file or
its resulting application state rather than relying only on a successful
Save click.

Report unresolved failures or limitations honestly.
