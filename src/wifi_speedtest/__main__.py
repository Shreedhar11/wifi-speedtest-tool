"""
__main__.py
===========

Entry point for ``python -m wifi_speedtest`` and the ``wifi-speedtest``
console script.

Responsibilities:
  - Configure logging (file + console)
  - Parse CLI arguments (--db-path, --port, --dashboard-only)
  - Dispatch to the interactive CLI or dashboard-only mode
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import __version__
from .config import DB_NAME, DEFAULT_PORT, LOG_FILE


def _setup_logging(log_file: str = LOG_FILE) -> None:
    """Configure dual logging: file (DEBUG) + console (INFO)."""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    # File handler — captures everything
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    root.addHandler(fh)

    # Console handler — info and above, compact format
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("  %(message)s"))
    root.addHandler(ch)

    # Suppress noisy third-party loggers
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("uvicorn").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


def _parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="wifi-speedtest",
        description="Wi-Fi Speedtest Tool — structured AP survey with live dashboard.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--db-path", type=str, default=DB_NAME,
        help=f"Path to the SQLite database file (default: {DB_NAME}).",
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT,
        help=f"Port for the dashboard server (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--dashboard-only", action="store_true",
        help="Launch only the dashboard (view historical data).",
    )
    parser.add_argument(
        "--survey", type=str, default=None,
        help="Filter dashboard to a specific survey name.",
    )
    return parser.parse_args()


def main() -> None:
    """Application entry point."""
    # Ensure stdout can handle unicode on Windows (cp1252 → utf-8).
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = _parse_args()
    _setup_logging()

    logger = logging.getLogger(__name__)
    logger.info("Wi-Fi Speedtest Tool v%s starting.", __version__)

    if args.dashboard_only:
        # Dashboard-only mode: just serve the web UI on existing data
        from .db.models import init_db
        from .dashboard.app import launch_dashboard
        import time

        db_path = args.db_path
        if not Path(db_path).exists():
            print(f"\n  [X] Database not found: {db_path}")
            print("  Run a survey first, or specify --db-path.")
            sys.exit(1)

        init_db(db_path)
        print(f"\n  [*] Dashboard-only mode")
        print(f"  Database: {db_path}")
        print(f"  URL: http://localhost:{args.port}")
        print("  Press Ctrl+C to stop.\n")

        launch_dashboard(
            db_path, port=args.port,
            survey_name=args.survey, open_browser=True,
        )

        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n  Goodbye!")
    else:
        # Full interactive survey mode
        from .cli import run
        run(db_path=args.db_path, port=args.port)


if __name__ == "__main__":
    main()
