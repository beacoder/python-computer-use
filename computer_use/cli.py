from __future__ import annotations

import argparse
import json
import sys


def _desktop():
    from computer_use.core.desktop import Desktop

    return Desktop()


def cmd_windows(_args) -> int:
    for w in _desktop().list_windows():
        i = w.info()
        print(f"{i.window_id}\t{i.is_active}\t{i.process_name}\t{i.title}")
    return 0


def cmd_active(_args) -> int:
    w = _desktop().get_active_window()
    if w is None:
        print("no active window", file=sys.stderr)
        return 1
    i = w.info()
    print(json.dumps(_info_dict(i), indent=2))
    return 0


def cmd_observe(args) -> int:
    d = _desktop()
    w = d.connect(args.title)
    print(json.dumps(w.observe(max_depth=args.depth, max_elements=args.max), indent=2))
    return 0


def cmd_find(args) -> int:
    d = _desktop()
    w = d.connect(args.title)
    els = w.find_all(role=args.role, name=args.name, automation_id=args.aid)
    print(json.dumps([e.element.to_dict() for e in els], indent=2))
    return 0


def cmd_screenshot(args) -> int:
    shot = _desktop().screenshot()
    out = args.output or "screenshot.png"
    with open(out, "wb") as f:
        f.write(shot.png_bytes)
    print(f"wrote {out} ({shot.width}x{shot.height})")
    return 0


def cmd_click(args) -> int:
    _desktop().click(args.x, args.y, button=args.button)
    return 0


def cmd_type(args) -> int:
    _desktop().type_text(args.text)
    return 0


def cmd_key(args) -> int:
    _desktop().press_key(args.key)
    return 0


def cmd_mcp(_args) -> int:
    from computer_use.mcp.server import main as mcp_main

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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="computer-use")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("windows", help="list visible windows").set_defaults(fn=cmd_windows)
    sub.add_parser("active", help="show active window").set_defaults(fn=cmd_active)

    sp = sub.add_parser("observe", help="dump accessibility tree of a window")
    sp.add_argument("title", help="window title substring")
    sp.add_argument("--depth", type=int, default=8)
    sp.add_argument("--max", type=int, default=500)
    sp.set_defaults(fn=cmd_observe)

    sp = sub.add_parser("find", help="find elements in a window")
    sp.add_argument("title")
    sp.add_argument("--role")
    sp.add_argument("--name")
    sp.add_argument("--aid", dest="aid")
    sp.set_defaults(fn=cmd_find)

    sp = sub.add_parser("screenshot")
    sp.add_argument("-o", "--output")
    sp.set_defaults(fn=cmd_screenshot)

    sp = sub.add_parser("click")
    sp.add_argument("x", type=int)
    sp.add_argument("y", type=int)
    sp.add_argument("--button", default="left", choices=["left", "right", "middle"])
    sp.set_defaults(fn=cmd_click)

    sp = sub.add_parser("type")
    sp.add_argument("text")
    sp.set_defaults(fn=cmd_type)

    sp = sub.add_parser("key")
    sp.add_argument("key", help="e.g. enter, ctrl+s")
    sp.set_defaults(fn=cmd_key)

    sub.add_parser("mcp", help="run the MCP server on stdio").set_defaults(fn=cmd_mcp)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
