"""
queries.py
==========

Data-access functions for the Wi-Fi Speedtest SQLite database.

Every function opens its own connection (via :func:`models.get_connection`)
so it is safe to call from any thread (CLI thread *and* dashboard thread).
"""

from __future__ import annotations

import csv
import io
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import get_connection

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Insert / Upsert
# ---------------------------------------------------------------------------


def insert_result(db_path: str | Path, result: dict[str, Any]) -> int:
    """Insert a single test-result row and return its ``id``.

    Parameters
    ----------
    db_path : str | Path
        Path to the SQLite database.
    result : dict
        Must contain at minimum: ``survey_name``, ``timestamp``,
        ``ap_label``, ``ssid``, ``iteration``, ``status``.
        All other columns are optional and default to ``NULL``.

    Returns
    -------
    int
        The auto-generated row id.
    """
    cols = [
        "survey_name", "timestamp", "ap_label", "ssid", "auth_type",
        "bssid", "rssi_dbm", "channel", "band",
        "iteration", "download_mbps", "upload_mbps", "ping_ms",
        "status",
    ]
    placeholders = ", ".join(["?"] * len(cols))
    col_names = ", ".join(cols)
    values = tuple(result.get(c) for c in cols)

    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            f"INSERT INTO test_results ({col_names}) VALUES ({placeholders})",
            values,
        )
        conn.commit()
        row_id = cur.lastrowid
        logger.debug("Inserted result id=%s for %s / %s", row_id, result.get("ap_label"), result.get("ssid"))
        return row_id
    finally:
        conn.close()


def upsert_ap_note(
    db_path: str | Path,
    survey_name: str,
    ap_label: str,
    note: str,
) -> None:
    """Insert or update a note for a specific AP in a survey.

    Uses ``INSERT OR REPLACE`` on the unique (survey_name, ap_label) pair.
    """
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO ap_notes (survey_name, ap_label, note, timestamp)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(survey_name, ap_label)
            DO UPDATE SET note = excluded.note, timestamp = excluded.timestamp
            """,
            (survey_name, ap_label, note, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
        logger.debug("Saved note for AP '%s'.", ap_label)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Delete (for retest)
# ---------------------------------------------------------------------------


def delete_results_for_ap_ssid(
    db_path: str | Path,
    survey_name: str,
    ap_label: str,
    ssid: str,
) -> int:
    """Delete all results for a specific AP + SSID combination.

    Used before a retest so stale data is replaced.

    Returns
    -------
    int
        Number of rows deleted.
    """
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "DELETE FROM test_results WHERE survey_name = ? AND ap_label = ? AND ssid = ?",
            (survey_name, ap_label, ssid),
        )
        conn.commit()
        deleted = cur.rowcount
        logger.info("Deleted %d old results for AP '%s' / SSID '%s'.", deleted, ap_label, ssid)
        return deleted
    finally:
        conn.close()


def delete_results_for_ap(
    db_path: str | Path,
    survey_name: str,
    ap_label: str,
) -> int:
    """Delete *all* results for a specific AP (all SSIDs).

    Returns the number of rows deleted.
    """
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "DELETE FROM test_results WHERE survey_name = ? AND ap_label = ?",
            (survey_name, ap_label),
        )
        conn.commit()
        deleted = cur.rowcount
        logger.info("Deleted %d old results for AP '%s'.", deleted, ap_label)
        return deleted
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Query helpers
# ---------------------------------------------------------------------------


# Columns to include in result queries (excludes deprecated snr_db,
# jitter_ms, packet_loss_pct that are never populated).
_RESULT_COLUMNS = (
    "survey_name, timestamp, ap_label, ssid, auth_type, "
    "bssid, rssi_dbm, channel, band, "
    "iteration, download_mbps, upload_mbps, ping_ms, status"
)


def get_all_results(
    db_path: str | Path,
    survey_name: str | None = None,
) -> list[dict[str, Any]]:
    """Return all test results, optionally filtered by survey name.

    Returns a list of dicts (one per row), ordered by timestamp descending.
    """
    conn = get_connection(db_path)
    try:
        if survey_name:
            rows = conn.execute(
                f"SELECT {_RESULT_COLUMNS} FROM test_results WHERE survey_name = ? ORDER BY timestamp DESC",
                (survey_name,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT {_RESULT_COLUMNS} FROM test_results ORDER BY timestamp DESC"
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_results_for_ap(
    db_path: str | Path,
    survey_name: str,
    ap_label: str,
) -> list[dict[str, Any]]:
    """Return results for a specific AP within a survey."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            f"SELECT {_RESULT_COLUMNS} FROM test_results WHERE survey_name = ? AND ap_label = ? ORDER BY ssid, iteration",
            (survey_name, ap_label),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_ap_notes(
    db_path: str | Path,
    survey_name: str,
) -> dict[str, str]:
    """Return a mapping of ``{ap_label: note}`` for the given survey."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT ap_label, note FROM ap_notes WHERE survey_name = ?",
            (survey_name,),
        ).fetchall()
        return {row["ap_label"]: row["note"] for row in rows}
    finally:
        conn.close()


def get_summary(
    db_path: str | Path,
    survey_name: str | None = None,
) -> dict[str, Any]:
    """Compute aggregate statistics for the dashboard summary cards.

    Returns
    -------
    dict
        Keys: ``total_aps``, ``total_tests``, ``pass_count``, ``fail_count``,
        ``error_count``, ``pass_rate``, ``avg_download``, ``avg_upload``,
        ``avg_ping``, ``avg_rssi``.
    """
    conn = get_connection(db_path)
    try:
        where = "WHERE survey_name = ?" if survey_name else ""
        params: tuple = (survey_name,) if survey_name else ()

        row = conn.execute(
            f"""
            SELECT
                COUNT(DISTINCT ap_label)                              AS total_aps,
                COUNT(*)                                              AS total_tests,
                SUM(CASE WHEN status = 'PASS' THEN 1 ELSE 0 END)     AS pass_count,
                SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END)     AS fail_count,
                SUM(CASE WHEN status = 'ERROR' THEN 1 ELSE 0 END)    AS error_count,
                ROUND(AVG(download_mbps), 2)                          AS avg_download,
                ROUND(AVG(upload_mbps), 2)                            AS avg_upload,
                ROUND(AVG(ping_ms), 2)                                AS avg_ping,
                ROUND(AVG(rssi_dbm), 1)                               AS avg_rssi
            FROM test_results
            {where}
            """,
            params,
        ).fetchone()

        data = dict(row) if row else {}
        total = data.get("total_tests", 0) or 0
        passed = data.get("pass_count", 0) or 0
        data["pass_rate"] = round((passed / total) * 100, 1) if total > 0 else 0.0
        return data
    finally:
        conn.close()


def get_surveys(db_path: str | Path) -> list[str]:
    """Return a list of distinct survey names in the database."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT DISTINCT survey_name FROM test_results ORDER BY survey_name"
        ).fetchall()
        return [row["survey_name"] for row in rows]
    finally:
        conn.close()


def delete_survey(db_path: str | Path, survey_name: str) -> None:
    """Delete all test results and notes associated with a survey."""
    conn = get_connection(db_path)
    try:
        conn.execute("DELETE FROM test_results WHERE survey_name = ?", (survey_name,))
        conn.execute("DELETE FROM ap_notes WHERE survey_name = ?", (survey_name,))
        conn.commit()
        logger.info("Deleted survey '%s'", survey_name)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------


def export_csv_bytes(
    db_path: str | Path,
    survey_name: str | None = None,
) -> bytes:
    """Export all results as CSV and return the file content as bytes.

    Suitable for streaming directly in an HTTP response.
    """
    results = get_all_results(db_path, survey_name)
    if not results:
        return b"No data available.\n"

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=results[0].keys())
    writer.writeheader()
    writer.writerows(results)

    return output.getvalue().encode("utf-8")
