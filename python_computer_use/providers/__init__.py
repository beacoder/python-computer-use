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
        from python_computer_use.providers.macos import MacOSProvider

        return MacOSProvider()
    raise ProviderUnavailableError(f"Unsupported platform: {system}")
