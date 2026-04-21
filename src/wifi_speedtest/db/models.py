"""
models.py
=========

SQLite schema definition and database initialisation.

Two tables are created:

* **test_results** – one row per speed-test iteration.
* **ap_notes**     – one optional free-text note per AP per survey.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SQL statements
# ---------------------------------------------------------------------------

_CREATE_TEST_RESULTS = """
CREATE TABLE IF NOT EXISTS test_results (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_name     TEXT    NOT NULL,
    timestamp       TEXT    NOT NULL,          -- ISO-8601
    ap_label        TEXT    NOT NULL,
    ssid            TEXT    NOT NULL,
    auth_type       TEXT,
    bssid           TEXT,
    rssi_dbm        REAL,
    channel         INTEGER,
    band            TEXT,
    snr_db          REAL,
    iteration       INTEGER NOT NULL,
    download_mbps   REAL,
    upload_mbps     REAL,
    ping_ms         REAL,
    jitter_ms       REAL,
    packet_loss_pct REAL,
    status          TEXT    NOT NULL           -- PASS / FAIL / ERROR
);
"""

_CREATE_AP_NOTES = """
CREATE TABLE IF NOT EXISTS ap_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_name TEXT    NOT NULL,
    ap_label    TEXT    NOT NULL,
    note        TEXT,
    timestamp   TEXT    NOT NULL,
    UNIQUE(survey_name, ap_label)
);
"""

# Index for fast dashboard queries filtered by survey.
_CREATE_INDEX_SURVEY = """
CREATE INDEX IF NOT EXISTS idx_results_survey
    ON test_results (survey_name);
"""

_CREATE_INDEX_AP = """
CREATE INDEX IF NOT EXISTS idx_results_ap
    ON test_results (survey_name, ap_label);
"""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def init_db(db_path: str | Path) -> None:
    """Create the database file and tables if they do not yet exist.

    This function is idempotent — safe to call multiple times.

    Parameters
    ----------
    db_path : str | Path
        Full path to the SQLite database file.  Parent directories are
        created automatically.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    logger.info("Initialising database at %s", db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute(_CREATE_TEST_RESULTS)
        cur.execute(_CREATE_AP_NOTES)
        cur.execute(_CREATE_INDEX_SURVEY)
        cur.execute(_CREATE_INDEX_AP)
        conn.commit()
        logger.info("Database tables verified / created.")
    finally:
        conn.close()


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Return a new SQLite connection with row-factory enabled.

    Each caller gets its own connection so the dashboard thread and the
    CLI thread never share a connection object (thread-safety).
    """
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn
