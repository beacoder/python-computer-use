from python_computer_use.providers.base import (
    AmbiguousElementError,
    DesktopProvider,
    ElementNotFoundError,
    NotForegroundError,
    OperationCancelled,
    OutcomeUnknownError,
    ProviderError,
    ProviderUnavailableError,
    SearchCapError,
    StaleRefError,
    WaitTimeout,
    WindowNotFoundError,
    retry,
)

__all__ = [
    "AmbiguousElementError",
    "DesktopProvider",
    "ElementNotFoundError",
    "NotForegroundError",
    "OperationCancelled",
    "OutcomeUnknownError",
    "ProviderError",
    "ProviderUnavailableError",
    "SearchCapError",
    "StaleRefError",
    "WaitTimeout",
    "WindowNotFoundError",
    "retry",
]


def create_provider() -> DesktopProvider:
    import platform

    system = platform.system()
    if system == "Windows":
        from python_computer_use.providers.windows import WindowsProvider

        return WindowsProvider()
    if system == "Darwin":
        raise ProviderUnavailableError("macOS provider not implemented yet (Phase 5)")
    if system == "Linux":
        raise ProviderUnavailableError("Linux provider not implemented yet (Phase 5)")
    raise ProviderUnavailableError(f"Unsupported platform: {system}")
