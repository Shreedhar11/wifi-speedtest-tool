"""
config.py
=========

Centralised application configuration and constants.

All tuneable parameters live here so they can be adjusted without
touching business logic.  Values can be overridden via CLI arguments
where noted.
"""

from __future__ import annotations

import os
from pathlib import Path
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Filesystem defaults
# ---------------------------------------------------------------------------

#: Default SQLite database filename (created in the current working directory).
DB_NAME: str = "wifi_speedtest.db"

#: Default log filename.
LOG_FILE: str = "wifi_speedtest.log"

#: Session state file for crash-recovery / resume.
SESSION_FILE: str = "wifi_speedtest_session.json"

# ---------------------------------------------------------------------------
# Dashboard defaults
# ---------------------------------------------------------------------------

#: Default port for the FastAPI dashboard server.
DEFAULT_PORT: int = 8001

#: How often the dashboard frontend polls for new data (seconds).
DASHBOARD_POLL_INTERVAL: int = 10

# ---------------------------------------------------------------------------
# Testing defaults
# ---------------------------------------------------------------------------

#: Default number of speed-test iterations per SSID per AP.
DEFAULT_ITERATIONS: int = 3

#: Number of connection attempts before marking a test as ERROR.
CONNECT_RETRIES: int = 3

#: Delay between connection retry attempts (seconds).
RETRY_DELAY_SECONDS: int = 5

#: Maximum time allowed for a single speed-test run (seconds).
SPEEDTEST_TIMEOUT: int = 60

#: Seconds to wait after issuing a connect command for the link to come up.
CONNECT_WAIT_SECONDS: int = 8

# ---------------------------------------------------------------------------
# Supported authentication types
# ---------------------------------------------------------------------------

AUTH_TYPES: dict[int, str] = {
    1: "Open",
    2: "PSK",
    3: "EAP-TLS",
    4: "PEAP",
    5: "Enterprise-Existing",
}

# ---------------------------------------------------------------------------
# Pass / Fail thresholds (user-configurable at runtime)
# ---------------------------------------------------------------------------


@dataclass
class Thresholds:
    """Configurable pass/fail criteria for each test result.

    A test is marked **PASS** only when *all* enabled thresholds are met.
    Set a value to ``None`` to disable that particular check.
    """

    min_download_mbps: float | None = 25.0
    min_upload_mbps: float | None = None
    max_ping_ms: float | None = 50.0
    min_rssi_dbm: float | None = -70.0

    def evaluate(self, result: dict) -> str:
        """Return ``'PASS'``, ``'FAIL'``, or ``'ERROR'`` for *result*.

        Parameters
        ----------
        result : dict
            Must contain keys matching the threshold field names
            (``download_mbps``, ``upload_mbps``, ``ping_ms``, ``rssi_dbm``).

        Returns
        -------
        str
            ``'PASS'`` if all enabled thresholds pass, ``'FAIL'`` otherwise.
            ``'ERROR'`` is *not* set here — it should be set by the caller
            when the test itself could not complete.
        """
        if self.min_download_mbps is not None:
            dl = result.get("download_mbps")
            if dl is None or dl < self.min_download_mbps:
                return "FAIL"

        if self.min_upload_mbps is not None:
            ul = result.get("upload_mbps")
            if ul is None or ul < self.min_upload_mbps:
                return "FAIL"

        if self.max_ping_ms is not None:
            ping = result.get("ping_ms")
            if ping is None or ping > self.max_ping_ms:
                return "FAIL"

        if self.min_rssi_dbm is not None:
            rssi = result.get("rssi_dbm")
            if rssi is None or rssi < self.min_rssi_dbm:
                return "FAIL"

        return "PASS"

    def to_dict(self) -> dict:
        """Serialise thresholds for JSON session file."""
        return {
            "min_download_mbps": self.min_download_mbps,
            "min_upload_mbps": self.min_upload_mbps,
            "max_ping_ms": self.max_ping_ms,
            "min_rssi_dbm": self.min_rssi_dbm,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Thresholds":
        """Deserialise from a JSON-compatible dict."""
        return cls(
            min_download_mbps=data.get("min_download_mbps"),
            min_upload_mbps=data.get("min_upload_mbps"),
            max_ping_ms=data.get("max_ping_ms"),
            min_rssi_dbm=data.get("min_rssi_dbm"),
        )
