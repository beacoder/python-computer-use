"""The PyObjC frameworks, imported in one place.

Importing fails off macOS (or without pyobjc) with ProviderUnavailableError,
so ``create_provider()`` can report it.
"""

from python_computer_use.providers.base import ProviderUnavailableError

try:
    import AppKit  # type: ignore[import-not-found]
    import ApplicationServices as AX  # type: ignore[import-not-found]
    import CoreFoundation  # type: ignore[import-not-found]
    import Quartz  # type: ignore[import-not-found]
except ImportError as exc:  # pragma: no cover
    raise ProviderUnavailableError(
        f"PyObjC frameworks unavailable: {exc}. Install pyobjc: pip install pyobjc"
    ) from exc

__all__ = ["AX", "AppKit", "CoreFoundation", "Quartz"]
