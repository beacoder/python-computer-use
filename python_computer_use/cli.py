from __future__ import annotations

import argparse
import json
import sys

from python_computer_use.core.errors import describe, error_code
from python_computer_use.providers.base import WaitTimeout

# Exit codes: 0 ok, 1 check failed or timed out, 2 bad arguments,
# 3 window/element not found, 4 any other error, 130 interrupted.
EXIT_CODES = {
    "timeout": 1,
    "invalid_argument": 2,
    "not_found": 3,
    "unknown_window": 3,
    "stale_ref": 3,
    "ambiguous": 3,
    "search_cap": 3,
}


def _desktop():
    from python_computer_use.core.desktop import Desktop

    return Desktop()


def cmd_windows(_args) -> int:
    # Use the enumerated info; re-reading fails if a window closes meanwhile.
    for i in _desktop().provider.list_windows():
        print(f"{i.window_id}\t{i.is_active}\t{i.process_name}\t{i.title}")
    return 0


def cmd_active(_args) -> int:
    i = _desktop().provider.get_active_window()
    if i is None:
        print("no active window", file=sys.stderr)
        return 1
    print(json.dumps(_info_dict(i), indent=2))
    return 0


def cmd_observe(args) -> int:
    d = _desktop()
    w = d.connect(args.title)
    obs = w.observe(
        max_depth=args.depth,
        max_elements=args.max,
        interactive_only=args.interactive,
        format="outline" if args.outline else "json",
    )
    print(obs["outline"] if args.outline else json.dumps(obs, indent=2))
    return 0


def cmd_find(args) -> int:
    d = _desktop()
    w = d.connect(args.title)
    els = w.find_all(role=args.role, name=args.name, automation_id=args.aid)
    print(json.dumps([e.element.to_dict() for e in els], indent=2))
    return 0


def cmd_screenshot(args) -> int:
    d = _desktop()
    kw = {
        "max_width": args.max_width,
        "image_format": args.image_format,
        "quality": args.quality,
    }
    if args.window:
        shot = d.connect(args.window).screenshot(**kw)
    elif args.region:
        try:
            left, top, width, height = (int(v) for v in args.region.split(","))
        except ValueError:
            raise ValueError(f"--region must be L,T,W,H integers, got {args.region!r}") from None
        from python_computer_use.core.types import Rect

        shot = d.screenshot(Rect(left, top, width, height), **kw)
    else:
        shot = d.screenshot(**kw)
    default_ext = "jpg" if args.image_format in ("jpeg", "jpg") else "png"
    out = args.output or f"screenshot.{default_ext}"
    with open(out, "wb") as f:
        f.write(shot.png_bytes)
    print(f"wrote {out} ({shot.image_width}x{shot.image_height})")
    return 0


def cmd_click(args) -> int:
    _desktop().click(args.x, args.y, button=args.button, method=args.method)
    return 0


def cmd_type(args) -> int:
    _desktop().type_text(args.text)
    return 0


def cmd_key(args) -> int:
    _desktop().press_key(args.key)
    return 0


def cmd_hotkey(args) -> int:
    _desktop().hotkey(*args.keys)
    return 0


def cmd_right_click(args) -> int:
    _desktop().right_click(args.x, args.y, method=args.method)
    return 0


def cmd_element(args) -> int:
    d = _desktop()
    w = d.connect(args.title)
    handle = w.find(role=args.role, name=args.name, automation_id=args.aid)
    if args.action == "click":
        handle.click()
    elif args.action == "value":
        print(handle.get_value())
    elif args.action == "set":
        if args.set is None:
            print("set requires --set VALUE", file=sys.stderr)
            return 1
        handle.set_value(args.set)
    elif args.action == "toggle":
        handle.toggle()
    elif args.action == "select":
        handle.select()
    elif args.action == "expand":
        handle.expand()
    elif args.action == "collapse":
        handle.collapse()
    elif args.action == "scroll-into-view":
        handle.scroll_into_view()
    elif args.action == "children":
        for kid in handle.children():
            e = kid.element
            print(f"{e.role}\t{e.name!r}\t{e.automation_id}\t{e.ref}")
    else:
        print(f"unknown action: {args.action}", file=sys.stderr)
        return 1
    return 0


def cmd_wait(args) -> int:
    d = _desktop()
    if args.mode == "window":
        try:
            w = d.wait_for_window(args.title, timeout=args.timeout)
        except WaitTimeout as exc:
            print(f"timeout: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(_info_dict(w.info()), indent=2))
        return 0
    w = d.connect(args.title)
    if args.mode == "hidden":
        handle = w.find(role=args.role, name=args.name, automation_id=args.aid)
        ok = w.wait_for_hidden(handle, timeout=args.timeout)
    elif args.mode == "enabled":
        handle = w.find(role=args.role, name=args.name, automation_id=args.aid)
        ok = w.wait_for_enabled(handle, timeout=args.timeout)
    elif args.mode == "active":
        ok = w.wait_for_active(timeout=args.timeout)
    elif args.mode == "stable":
        ok = w.wait_for_stable(timeout=args.timeout)
    else:
        try:
            handle = w.wait_for_element(
                role=args.role, name=args.name, automation_id=args.aid, timeout=args.timeout
            )
        except WaitTimeout as exc:
            print(f"timeout: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(handle.element.to_dict(), indent=2))
        return 0
    print(json.dumps({"ok": ok}))
    return 0 if ok else 1


def cmd_verify(args) -> int:
    if args.check in ("value", "state") and args.expected is None:
        raise ValueError(f"verify {args.check} requires --expected")
    d = _desktop()
    w = d.connect(args.title)
    handle = w.find(role=args.role, name=args.name, automation_id=args.aid)
    if args.check == "value":
        ok = w.verify_value(handle, args.expected)
    elif args.check == "state":
        ok = w.verify_state(handle, args.expected)
    elif args.check == "visible":
        ok = w.verify_visible(handle)
    else:
        print(f"unknown check: {args.check}", file=sys.stderr)
        return 1
    print(json.dumps({"verified": ok}))
    return 0 if ok else 1


def cmd_mcp(_args) -> int:
    from python_computer_use.mcp.server import main as mcp_main

    mcp_main()
    return 0


def _info_dict(i) -> dict:
    return {
        "window_id": i.window_id,
        "title": i.title,
        "process_name": i.process_name,
        "rect": {
            "left": i.rect.left,
            "top": i.rect.top,
            "width": i.rect.width,
            "height": i.rect.height,
        },
        "is_active": i.is_active,
    }


_METHOD_HELP = "input = real mouse (default); message = posted, cursor stays"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python-computer-use")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("windows", help="list visible windows").set_defaults(fn=cmd_windows)
    sub.add_parser("active", help="show active window").set_defaults(fn=cmd_active)

    sp = sub.add_parser("observe", help="dump accessibility tree of a window")
    sp.add_argument("title", help="window title substring")
    sp.add_argument("--depth", type=int, default=8)
    sp.add_argument("--max", type=int, default=500)
    sp.add_argument("--outline", action="store_true", help="compact indented text view")
    sp.add_argument("--interactive", action="store_true", help="actionable elements only")
    sp.set_defaults(fn=cmd_observe)

    sp = sub.add_parser("find", help="find elements in a window")
    sp.add_argument("title")
    sp.add_argument("--role")
    sp.add_argument("--name")
    sp.add_argument("--aid", dest="aid")
    sp.set_defaults(fn=cmd_find)

    sp = sub.add_parser(
        "screenshot",
        help="capture the virtual desktop, a window (--window), or a region (--region L,T,W,H)",
    )
    sp.add_argument("-o", "--output")
    sp.add_argument("--window", help="window title substring to capture")
    sp.add_argument("--region", help="left,top,width,height in virtual-desktop coordinates")
    sp.add_argument(
        "--max-width", type=int, default=0, help="downscale to at most this width (0 = native)"
    )
    sp.add_argument(
        "--format", dest="image_format", default="png", choices=["png", "jpeg"], help="image format"
    )
    sp.add_argument("--quality", type=int, default=85, help="JPEG quality 1-100")
    sp.set_defaults(fn=cmd_screenshot)

    sp = sub.add_parser("click")
    sp.add_argument("x", type=int)
    sp.add_argument("y", type=int)
    sp.add_argument("--button", default="left", choices=["left", "right", "middle"])
    sp.add_argument("--method", default="input", choices=["input", "message"], help=_METHOD_HELP)
    sp.set_defaults(fn=cmd_click)

    sp = sub.add_parser("type")
    sp.add_argument("text")
    sp.set_defaults(fn=cmd_type)

    sp = sub.add_parser("key")
    sp.add_argument("key", help="e.g. enter, ctrl+s")
    sp.set_defaults(fn=cmd_key)

    sp = sub.add_parser("hotkey", help="press keys together, e.g. hotkey ctrl shift s")
    sp.add_argument("keys", nargs="+", help="keys to press together")
    sp.set_defaults(fn=cmd_hotkey)

    sp = sub.add_parser("right-click", help="right-click at screen coordinates")
    sp.add_argument("x", type=int)
    sp.add_argument("y", type=int)
    sp.add_argument("--method", default="input", choices=["input", "message"], help=_METHOD_HELP)
    sp.set_defaults(fn=cmd_right_click)

    sp = sub.add_parser(
        "element",
        help=("act on a located element (click/value/set/toggle/select/expand/collapse/children)"),
    )
    sp.add_argument("title", help="window title substring")
    sp.add_argument(
        "action",
        choices=[
            "click",
            "value",
            "set",
            "toggle",
            "select",
            "expand",
            "collapse",
            "scroll-into-view",
            "children",
        ],
    )
    sp.add_argument("--role")
    sp.add_argument("--name")
    sp.add_argument("--aid", dest="aid")
    sp.add_argument("--set", dest="set", help="value for the set action")
    sp.set_defaults(fn=cmd_element)

    sp = sub.add_parser(
        "wait",
        help="wait for an element/window: appear (default), hidden, enabled, active, stable, window",
    )
    sp.add_argument("title", help="window title substring")
    sp.add_argument(
        "--mode",
        default="appear",
        choices=["appear", "hidden", "enabled", "active", "stable", "window"],
    )
    sp.add_argument("--role")
    sp.add_argument("--name")
    sp.add_argument("--aid", dest="aid")
    sp.add_argument("--timeout", type=float, default=10.0)
    sp.set_defaults(fn=cmd_wait)

    sp = sub.add_parser("verify", help="verify an element's value/state/visibility")
    sp.add_argument("title", help="window title substring")
    sp.add_argument("check", choices=["value", "state", "visible"])
    sp.add_argument("--role")
    sp.add_argument("--name")
    sp.add_argument("--aid", dest="aid")
    sp.add_argument("--expected", help="expected value or state")
    sp.set_defaults(fn=cmd_verify)

    sub.add_parser("mcp", help="run the MCP server on stdio").set_defaults(fn=cmd_mcp)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"error: {describe(exc)}", file=sys.stderr)
        return EXIT_CODES.get(error_code(exc), 4)


if __name__ == "__main__":
    raise SystemExit(main())
