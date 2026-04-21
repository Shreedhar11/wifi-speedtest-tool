"""
app.py
======

FastAPI dashboard server that reads from the SQLite database and serves
a live-updating web interface.

Designed to run in a **background daemon thread** so the CLI can
continue collecting data while the dashboard auto-refreshes.
"""

from __future__ import annotations

import logging
import threading
import webbrowser
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..db import queries

logger = logging.getLogger(__name__)

import sys

# Resolve paths relative to this file or the PyInstaller temporary directory
if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
    _THIS_DIR = Path(sys._MEIPASS) / "wifi_speedtest" / "dashboard"
else:
    _THIS_DIR = Path(__file__).resolve().parent

_TEMPLATES_DIR = _THIS_DIR / "templates"
_STATIC_DIR = _THIS_DIR / "static"


def _compute_summary_from_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive summary statistics from an already-fetched result list.

    This avoids the race condition where a separate ``get_summary()``
    query (on its own DB connection) could see a newly-inserted row
    that was not present in the ``get_all_results()`` call, causing
    the summary total to exceed the number of rows in the table.
    """
    total = len(results)
    if total == 0:
        return {
            "total_aps": 0, "total_tests": 0,
            "pass_count": 0, "fail_count": 0, "error_count": 0,
            "pass_rate": 0.0,
            "avg_download": 0, "avg_upload": 0,
            "avg_ping": 0, "avg_rssi": 0,
        }

    aps = set()
    pass_count = fail_count = error_count = 0
    dl_vals, ul_vals, ping_vals, rssi_vals = [], [], [], []

    for r in results:
        aps.add(r.get("ap_label"))
        status = r.get("status", "")
        if status == "PASS":
            pass_count += 1
        elif status == "FAIL":
            fail_count += 1
        else:
            error_count += 1

        if r.get("download_mbps") is not None:
            dl_vals.append(r["download_mbps"])
        if r.get("upload_mbps") is not None:
            ul_vals.append(r["upload_mbps"])
        if r.get("ping_ms") is not None:
            ping_vals.append(r["ping_ms"])
        if r.get("rssi_dbm") is not None:
            rssi_vals.append(r["rssi_dbm"])

    avg = lambda vals: round(sum(vals) / len(vals), 2) if vals else 0

    return {
        "total_aps": len(aps),
        "total_tests": total,
        "pass_count": pass_count,
        "fail_count": fail_count,
        "error_count": error_count,
        "pass_rate": round((pass_count / total) * 100, 1) if total > 0 else 0.0,
        "avg_download": avg(dl_vals),
        "avg_upload": avg(ul_vals),
        "avg_ping": avg(ping_vals),
        "avg_rssi": round(sum(rssi_vals) / len(rssi_vals), 1) if rssi_vals else 0,
    }


def create_app(db_path: str | Path, survey_name: str | None = None) -> FastAPI:
    """Build and return the FastAPI application instance.

    Parameters
    ----------
    db_path : str | Path
        Path to the SQLite database.
    survey_name : str | None
        If provided, filters dashboard data to this survey only.
    """
    app = FastAPI(title="Wi-Fi Speedtest Dashboard", version="1.0.0")

    # Mount static assets (CSS, JS)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    # Jinja2 template engine
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

    # Store config in app state for access in route handlers
    app.state.db_path = str(db_path)
    app.state.survey_name = survey_name

    # ----- Routes ---------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        """Render the main dashboard page."""
        db = app.state.db_path
        
        # Override with query param if present
        query_survey = request.query_params.get("survey")
        if query_survey == "all":
            survey = None
        elif query_survey:
            survey = query_survey
        else:
            survey = app.state.survey_name
        results = queries.get_all_results(db, survey)
        summary = _compute_summary_from_results(results)
        ap_notes = queries.get_ap_notes(db, survey) if survey else {}
        surveys_list = queries.get_surveys(db)

        response = templates.TemplateResponse(
            request,
            "index.html",
            context={
                "summary": summary,
                "results": results,
                "ap_notes": ap_notes,
                "surveys": surveys_list,
                "current_survey": survey or "All Surveys",
            },
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response

    @app.get("/api/results")
    async def api_results(request: Request):
        """JSON endpoint returning all test results (polled by frontend).

        Summary statistics are computed from the *same* result set to
        avoid a race condition where an INSERT between the two separate
        queries would cause the summary count to exceed the number of
        table rows (the 'n-1 row' bug).
        """
        db = app.state.db_path
        
        query_survey = request.query_params.get("survey")
        if query_survey == "all":
            survey = None
        elif query_survey:
            survey = query_survey
        else:
            survey = app.state.survey_name
        results = queries.get_all_results(db, survey)

        # Compute summary from the same result list to guarantee consistency
        summary = _compute_summary_from_results(results)

        response = JSONResponse(content={
            "results": results,
            "summary": summary,
            "ap_notes": queries.get_ap_notes(db, survey) if survey else {},
        })
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response

    @app.get("/api/summary")
    async def api_summary(request: Request):
        """JSON endpoint for summary statistics only."""
        db = app.state.db_path
        
        query_survey = request.query_params.get("survey")
        if query_survey == "all":
            survey = None
        elif query_survey:
            survey = query_survey
        else:
            survey = app.state.survey_name
        return JSONResponse(content=queries.get_summary(db, survey))

    @app.get("/export/csv")
    async def export_csv(request: Request):
        """Stream the database contents as a downloadable CSV file."""
        db = app.state.db_path
        
        query_survey = request.query_params.get("survey")
        if query_survey == "all":
            survey = None
        elif query_survey:
            survey = query_survey
        else:
            survey = app.state.survey_name
        csv_bytes = queries.export_csv_bytes(db, survey)
        filename = f"wifi_speedtest_{survey or 'all'}.csv"
        return StreamingResponse(
            iter([csv_bytes]),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.delete("/api/surveys/{survey_name}")
    async def api_delete_survey(survey_name: str):
        """Delete all results and notes for a specific survey."""
        db = app.state.db_path
        queries.delete_survey(db, survey_name)
        return JSONResponse(content={"status": "success", "survey_name": survey_name})

    return app


def launch_dashboard(
    db_path: str | Path,
    port: int = 8000,
    survey_name: str | None = None,
    open_browser: bool = True,
) -> threading.Thread:
    """Start the dashboard in a background daemon thread.

    Parameters
    ----------
    db_path : str | Path
        Path to the SQLite database.
    port : int
        Port to bind the server on.
    survey_name : str | None
        Filter dashboard to a specific survey.
    open_browser : bool
        If ``True``, opens the default browser to the dashboard URL.

    Returns
    -------
    threading.Thread
        The daemon thread running uvicorn.
    """
    import uvicorn

    app = create_app(db_path, survey_name)
    url = f"http://localhost:{port}"

    def _run():
        uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")

    thread = threading.Thread(target=_run, daemon=True, name="dashboard")
    thread.start()
    logger.info("Dashboard started at %s", url)

    if open_browser:
        # Small delay to let uvicorn bind the port
        import time
        time.sleep(1.5)
        webbrowser.open(url)
        logger.info("Opened browser to %s", url)

    return thread
