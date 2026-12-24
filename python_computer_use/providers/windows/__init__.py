"""Windows provider: UI Automation (comtypes) for the tree, SendInput for input.

Fails on import off Windows; always go through ``create_provider()``. The
``_win32`` import comes first: it makes the process Per-Monitor-V2 DPI aware,
which must happen before any UIA or GDI call.
"""

from python_computer_use.providers.windows import _win32  # noqa: F401  (DPI awareness first)
from python_computer_use.providers.windows.provider import WindowsProvider

__all__ = ["WindowsProvider"]
