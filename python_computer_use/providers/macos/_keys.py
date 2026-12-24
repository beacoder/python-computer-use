"""Mac virtual key codes, CGEventFlags masks and chord resolution. Pure Python."""

from __future__ import annotations

from python_computer_use.providers.base import ProviderError

# Mac virtual key codes (kVK_*). Names follow core.keys.VK so a chord means the
# same key on both platforms: "delete"/"del" is FORWARD delete (VK_DELETE), and
# "backspace" is the key macOS labels "delete".
_MAC_KEY_CODES: dict[str, int] = {
    "return": 36,
    "enter": 36,
    "tab": 48,
    "space": 49,
    "backspace": 51,
    "delete": 117,
    "del": 117,
    "forwarddelete": 117,
    # No Insert key on Mac keyboards; kVK_Help sits in its place.
    "insert": 114,
    "ins": 114,
    "help": 114,
    "clear": 71,
    "esc": 53,
    "escape": 53,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pgup": 116,
    "pagedown": 121,
    "pgdn": 121,
    "capslock": 57,
    # Physical keys by name, like VK_OEM_*: "plus" is the =/+ key.
    "plus": 24,
    "minus": 27,
    "comma": 43,
    "period": 47,
    # Keypad.
    "num0": 82,
    "num1": 83,
    "num2": 84,
    "num3": 85,
    "num4": 86,
    "num5": 87,
    "num6": 88,
    "num7": 89,
    "num8": 91,
    "num9": 92,
    "multiply": 67,
    "add": 69,
    "subtract": 78,
    "decimal": 65,
    "divide": 75,
    "volumeup": 72,
    "volumedown": 73,
    "volumemute": 74,
    "f1": 122,
    "f2": 120,
    "f3": 99,
    "f4": 118,
    "f5": 96,
    "f6": 97,
    "f7": 98,
    "f8": 100,
    "f9": 101,
    "f10": 109,
    "f11": 103,
    "f12": 111,
    "f13": 105,
    "f14": 107,
    "f15": 113,
    "f16": 106,
    "f17": 64,
    "f18": 79,
    "f19": 80,
    "f20": 90,
}

# Flags real keyboards set on these keys (kCGEventFlagMaskNumericPad /
# kCGEventFlagMaskSecondaryFn). Some text views ignore Shift+arrow selection
# without them; it is the macOS counterpart of Windows' EXTENDED_VKS.
_FLAG_NUMERIC_PAD = 1 << 21
_FLAG_SECONDARY_FN = 1 << 23
_KEY_EXTRA_FLAGS: dict[int, int] = {
    **{code: _FLAG_NUMERIC_PAD | _FLAG_SECONDARY_FN for code in (123, 124, 125, 126)},
    # forward delete, help, home, end, page up/down
    **{code: _FLAG_SECONDARY_FN for code in (117, 114, 115, 119, 116, 121)},
    # F1-F20
    **{
        code: _FLAG_SECONDARY_FN
        for code in (
            122,
            120,
            99,
            118,
            96,
            97,
            98,
            100,
            101,
            109,
            103,
            111,
            105,
            107,
            113,
            106,
            64,
            79,
            80,
            90,
        )
    },
    # keypad digits, operators, clear
    **{
        code: _FLAG_NUMERIC_PAD
        for code in (82, 83, 84, 85, 86, 87, 88, 89, 91, 92, 67, 69, 78, 65, 75, 71)
    },
}

# CGEventFlags masks (kCGEventFlagMask*). Not the Carbon shiftKey/cmdKey
# EventModifiers values, which CGEventSetFlags does not understand.
_FLAG_SHIFT = 1 << 17
_FLAG_CONTROL = 1 << 18
_FLAG_ALTERNATE = 1 << 19
_FLAG_COMMAND = 1 << 20

# Modifier name -> (key code, flag). "win" maps to Command, the key in its place.
_MODIFIERS: dict[str, tuple[int, int]] = {
    "shift": (56, _FLAG_SHIFT),
    "ctrl": (59, _FLAG_CONTROL),
    "control": (59, _FLAG_CONTROL),
    "alt": (58, _FLAG_ALTERNATE),
    "option": (58, _FLAG_ALTERNATE),
    "cmd": (55, _FLAG_COMMAND),
    "command": (55, _FLAG_COMMAND),
    "win": (55, _FLAG_COMMAND),
    "lwin": (55, _FLAG_COMMAND),
    "rwin": (54, _FLAG_COMMAND),
}

# US-layout key codes for single characters, so "cmd+s" presses the S key
# rather than typing "s" as text (which ignores the modifier).
_CHAR_KEY_CODES: dict[str, int] = {
    "a": 0,
    "s": 1,
    "d": 2,
    "f": 3,
    "h": 4,
    "g": 5,
    "z": 6,
    "x": 7,
    "c": 8,
    "v": 9,
    "b": 11,
    "q": 12,
    "w": 13,
    "e": 14,
    "r": 15,
    "y": 16,
    "t": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "=": 24,
    "9": 25,
    "7": 26,
    "-": 27,
    "8": 28,
    "0": 29,
    "]": 30,
    "o": 31,
    "u": 32,
    "[": 33,
    "i": 34,
    "p": 35,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "`": 50,
}

# Shifted US-layout characters -> the unshifted key that produces them, so
# "ctrl++" or "@" work like on Windows (VkKeyScanW adds Shift there too).
_SHIFTED_CHARS: dict[str, str] = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "-",
    "+": "=",
    "{": "[",
    "}": "]",
    "|": "\\",
    ":": ";",
    '"': "'",
    "<": ",",
    ">": ".",
    "?": "/",
    "~": "`",
}


def _chord_keys(parts: list[str]) -> tuple[list[str], list[int]]:
    """Split parsed chord parts into (modifier names, key codes).

    A shifted character adds Shift. A chord made only of modifiers
    (``"shift"``) presses those modifiers, as on Windows.
    """
    mods: list[str] = []
    codes: list[int] = []

    def add_mod(name: str) -> None:
        if all(_MODIFIERS[m][0] != _MODIFIERS[name][0] for m in mods):
            mods.append(name)

    for part in parts:
        if part in _MODIFIERS:
            add_mod(part)
            continue
        code = _MAC_KEY_CODES.get(part)
        if code is None:
            code = _CHAR_KEY_CODES.get(part)
        if code is None and part in _SHIFTED_CHARS:
            add_mod("shift")
            code = _CHAR_KEY_CODES[_SHIFTED_CHARS[part]]
        if code is None:
            raise ProviderError(f"Unknown key: {part!r}")
        codes.append(code)
    return mods, codes
