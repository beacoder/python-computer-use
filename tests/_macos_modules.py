"""Test helper: the macOS provider package seen as one namespace.

The provider is split across submodules (``_ax``, ``_events``, ``_keys``,
``provider``). A helper such as ``_ax_get`` is defined in ``_ax`` and imported
into ``provider``, so patching it in one module only would silently leave the
other calling the real one. ``MacModules.patch`` patches the name in every
submodule that holds it, which is what patching the old single module did.
"""

from __future__ import annotations

import contextlib
import importlib
import sys
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock, patch

PACKAGE = "python_computer_use.providers.macos"
SUBMODULES = ("provider", "_ax", "_events", "_keys", "_frameworks")
FRAMEWORKS = ("AppKit", "ApplicationServices", "CoreFoundation", "Quartz")


class _MultiPatch:
    """One logical patch over several modules; usable as ``with`` or start/stop."""

    def __init__(self, modules: list[ModuleType], name: str, value: Any) -> None:
        self._patches = [patch.object(m, name, value) for m in modules]
        self._stack: contextlib.ExitStack | None = None

    def start(self) -> None:
        self._stack = contextlib.ExitStack()
        for p in self._patches:
            self._stack.enter_context(p)

    def stop(self) -> None:
        if self._stack is not None:
            self._stack.close()
            self._stack = None

    def __enter__(self) -> _MultiPatch:
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()


class MacModules:
    """Attribute reads search the submodules; ``patch`` writes to all holders."""

    def __init__(self, modules: dict[str, ModuleType]) -> None:
        self._modules = modules

    def __getattr__(self, name: str) -> Any:
        for module in self._modules.values():
            if hasattr(module, name):
                return getattr(module, name)
        raise AttributeError(name)

    def module(self, name: str) -> ModuleType:
        return self._modules[name]

    def patch(self, name: str, value: Any) -> _MultiPatch:
        holders = [m for m in self._modules.values() if name in vars(m)]
        if not holders:
            raise AttributeError(f"no macOS provider module defines {name!r}")
        return _MultiPatch(holders, name, value)


def _submodules() -> dict[str, ModuleType]:
    importlib.import_module(PACKAGE)
    return {name: importlib.import_module(f"{PACKAGE}.{name}") for name in SUBMODULES}


def load_real() -> MacModules:
    """The provider against the real PyObjC frameworks (macOS only)."""
    return MacModules(_submodules())


def load_fake() -> tuple[MacModules, dict[str, MagicMock]]:
    """Fresh provider modules bound to fake frameworks; returns (modules, fakes)."""
    fakes = {name: MagicMock(name=name) for name in FRAMEWORKS}
    # Import real dependencies first: patch.dict drops modules first imported
    # inside it, which would leave the provider with orphaned copies.
    import PIL.Image  # noqa: F401
    import PIL.PngImagePlugin  # noqa: F401

    import python_computer_use.core.keys  # noqa: F401
    import python_computer_use.core.types  # noqa: F401
    import python_computer_use.providers._common  # noqa: F401
    import python_computer_use.providers.base  # noqa: F401

    _forget_package()
    with patch.dict(sys.modules, fakes):
        modules = _submodules()
    _forget_package()
    return MacModules(modules), fakes


def _forget_package() -> None:
    """Drop the fake-bound package so a later real import never sees it."""
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]
    import python_computer_use.providers as providers_pkg

    providers_pkg.__dict__.pop("macos", None)
