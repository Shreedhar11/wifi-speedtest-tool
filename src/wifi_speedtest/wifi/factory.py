"""
factory.py
==========

OS-detection factory that returns the correct Wi-Fi handler for the
current platform.
"""

from __future__ import annotations

import platform
import logging

from .base import WifiHandler

logger = logging.getLogger(__name__)


class UnsupportedPlatformError(RuntimeError):
    """Raised when the tool is run on an unsupported OS."""


def get_wifi_handler() -> WifiHandler:
    """Return a :class:`WifiHandler` subclass for the current OS.

    Raises
    ------
    UnsupportedPlatformError
        If the OS is not Windows or macOS.
    """
    system = platform.system()

    if system == "Windows":
        from .windows import WindowsWifiHandler
        logger.info("Detected Windows — using netsh wlan handler.")
        return WindowsWifiHandler()

    if system == "Darwin":
        from .macos import MacOSWifiHandler
        logger.info("Detected macOS — using networksetup/airport handler.")
        return MacOSWifiHandler()

    raise UnsupportedPlatformError(
        f"Unsupported operating system: {system}. "
        "This tool supports Windows and macOS only."
    )
