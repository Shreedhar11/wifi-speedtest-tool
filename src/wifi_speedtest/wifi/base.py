"""
base.py
=======

Abstract base class that every OS-specific Wi-Fi handler must implement.

This ensures a consistent interface regardless of whether the tool runs
on Windows (``netsh``) or macOS (``networksetup`` / ``airport``).
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any


@dataclass
class WifiMetadata:
    """Container for Wi-Fi connection metadata gathered after connecting.

    All fields are optional because not every OS command exposes every
    metric.  The CLI and database layer handle ``None`` gracefully.
    """

    ssid: str | None = None
    bssid: str | None = None
    rssi_dbm: float | None = None
    channel: int | None = None
    band: str | None = None
    auth_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise to a flat dict suitable for DB insertion."""
        return {
            "ssid": self.ssid,
            "bssid": self.bssid,
            "rssi_dbm": self.rssi_dbm,
            "channel": self.channel,
            "band": self.band,
            "auth_type": self.auth_type,
        }


class WifiHandler(abc.ABC):
    """Abstract Wi-Fi handler.

    Subclasses implement OS-specific commands for profile management,
    connection, metadata retrieval, and cleanup.
    """

    # ----- connection management ------------------------------------------

    @abc.abstractmethod
    def connect(
        self,
        ssid: str,
        auth_type: str,
        *,
        password: str | None = None,
        username: str | None = None,
        cert_path: str | None = None,
        ca_cert_path: str | None = None,
        identity: str | None = None,
    ) -> bool:
        """Attempt to connect to the given SSID.

        Parameters
        ----------
        ssid : str
            The wireless network name.
        auth_type : str
            One of ``'Open'``, ``'PSK'``, ``'EAP-TLS'``, ``'PEAP'``.
        password : str, optional
            Pre-shared key (for PSK) or inner password (for PEAP).
        username : str, optional
            Username for PEAP-MSCHAPv2.
        cert_path : str, optional
            Path to client certificate (for EAP-TLS).
        ca_cert_path : str, optional
            Path to CA certificate.
        identity : str, optional
            Outer identity / certificate CN.

        Returns
        -------
        bool
            ``True`` if the connection was established successfully.
        """

    @abc.abstractmethod
    def disconnect(self) -> bool:
        """Disconnect from the current wireless network.

        Returns ``True`` on success.
        """

    @abc.abstractmethod
    def scan_ssids(self) -> list[str]:
        """Scan and return a list of visible SSIDs.
        
        Returns
        -------
        list[str]
            A sorted list of unique SSID names currently visible to the adapter.
        """

    # ----- metadata -------------------------------------------------------

    @abc.abstractmethod
    def get_wifi_metadata(self) -> WifiMetadata:
        """Gather signal / channel / BSSID information for the current
        connection.

        Should be called *after* a successful :meth:`connect`.
        """

    # ----- cleanup --------------------------------------------------------

    @abc.abstractmethod
    def cleanup_profile(self, ssid: str) -> None:
        """Remove any temporary profiles, keychain entries, or
        configuration artefacts created during :meth:`connect`.

        This is called after each AP test cycle to avoid polluting the
        system with leftover profiles.
        """
