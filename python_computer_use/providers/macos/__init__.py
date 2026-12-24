"""macOS provider: the Accessibility API (PyObjC) for the tree, CGEvent for input.

Requires Accessibility permission in System Settings > Privacy & Security.
Fails on import off macOS; always go through ``create_provider()``.

Coordinates are in POINTS, not physical pixels: AX, CGEvent and mss all use
the same point space on macOS, so rects pass straight through. This differs
from the Windows provider, where the space is physical pixels.
"""

from python_computer_use.providers.macos.provider import MacOSProvider

__all__ = ["MacOSProvider"]
