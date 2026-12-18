from python_computer_use.providers.base import (
    AmbiguousElementError,
    DesktopProvider,
    ElementNotFoundError,
    ProviderError,
    SearchCapError,
    StaleRefError,
    WaitTimeout,
    retry,
)

__all__ = [
    "AmbiguousElementError",
    "DesktopProvider",
    "ElementNotFoundError",
    "ProviderError",
    "SearchCapError",
    "StaleRefError",
    "WaitTimeout",
    "retry",
]


def create_provider() -> DesktopProvider:
    import platform

    system = platform.system()
    if system == "Windows":
        from python_computer_use.providers.windows import WindowsProvider

        return WindowsProvider()
    if system == "Darwin":
        raise ProviderError("macOS provider not implemented yet (Phase 5)")
    if system == "Linux":
        raise ProviderError("Linux provider not implemented yet (Phase 5)")
    raise ProviderError(f"Unsupported platform: {system}")
