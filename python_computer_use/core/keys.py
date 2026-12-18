"""Key names, chord parsing and UTF-16 splitting. Platform-free so it is testable anywhere.

Virtual-key codes are the Windows VK_* values; a future provider maps them to its own codes.
"""

from __future__ import annotations

VK: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "clear": 0x0C,
    "return": 0x0D,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "menu": 0x5D,
    "multiply": 0x6A,
    "add": 0x6B,
    "subtract": 0x6D,
    "decimal": 0x6E,
    "divide": 0x6F,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "volumemute": 0xAD,
    "volumedown": 0xAE,
    "volumeup": 0xAF,
    # Physical keys by name (VK_OEM_PLUS/COMMA/MINUS/PERIOD): "ctrl+plus"
    # zooms on any layout. Single characters ("+", "@", ";") are not listed:
    # the provider resolves them through the active keyboard layout.
    "plus": 0xBB,
    "comma": 0xBC,
    "minus": 0xBD,
    "period": 0xBE,
}
for _i in range(10):
    VK[str(_i)] = 0x30 + _i
    VK[f"num{_i}"] = 0x60 + _i
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    VK[_c] = 0x41 + _i
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i

# Keys that need KEYEVENTF_EXTENDEDKEY; without it, arrows/home/end/... are
# read as the numpad keys on the same scan code (digits when NumLock is on).
EXTENDED_VKS = frozenset(
    {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90}
)


def parse_chord(key: str) -> list[str]:
    """Split ``"ctrl+shift+s"`` into lowercase key names; ``"ctrl++"`` ends in ``"+"``."""
    k = key.strip().lower()
    if k == "+":
        return ["+"]
    parts = [*k[:-2].split("+"), "+"] if k.endswith("++") else k.split("+")
    parts = [p.strip() for p in parts]
    if not k or any(not p for p in parts):
        raise ValueError(f"Invalid key chord: {key!r}")
    return parts


def utf16_units(ch: str) -> list[int]:
    """UTF-16 code units of *ch*: two (a surrogate pair) for characters above U+FFFF."""
    data = ch.encode("utf-16-le", "surrogatepass")
    return [int.from_bytes(data[i : i + 2], "little") for i in range(0, len(data), 2)]
