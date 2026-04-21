"""
speedtest_runner.py
===================

Thin wrapper around the ``speedtest-cli`` Python API.

Runs download/upload/ping tests and returns a normalised dict suitable
for direct insertion into the database.
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)


def run_speedtest() -> dict:
    """Execute a full speed test (server selection → download → upload).

    Returns
    -------
    dict
        Keys: ``download_mbps``, ``upload_mbps``, ``ping_ms``, ``status``.

        On failure, numeric values are ``None`` and ``status`` is ``'ERROR'``.
    """
    result = {
        "download_mbps": None,
        "upload_mbps": None,
        "ping_ms": None,
        "status": "ERROR",
    }

    try:
        import speedtest  # type: ignore[import-untyped]

        logger.info("Initialising speedtest client...")
        st = speedtest.Speedtest()

        logger.info("Selecting best server...")
        st.get_best_server()
        server = st.best
        logger.info("Server: %s (%s) — ping %.1f ms",
                     server.get("sponsor", "?"),
                     server.get("name", "?"),
                     server.get("latency", 0))

        logger.info("Testing download speed...")
        dl_bits = st.download()  # bits per second

        logger.info("Testing upload speed...")
        ul_bits = st.upload()    # bits per second

        # Retrieve results dict from speedtest-cli
        results = st.results.dict()

        result["download_mbps"] = round(dl_bits / 1_000_000, 2)
        result["upload_mbps"] = round(ul_bits / 1_000_000, 2)
        result["ping_ms"] = round(results.get("ping", 0), 2)


        result["status"] = "PENDING"  # Will be evaluated by Thresholds
        logger.info(
            "Speedtest complete: ↓ %.1f Mbps  ↑ %.1f Mbps  Ping %.1f ms",
            result["download_mbps"],
            result["upload_mbps"],
            result["ping_ms"],
        )

    except Exception as exc:
        logger.error("Speedtest failed: %s", exc, exc_info=True)
        result["status"] = "ERROR"

    return result
