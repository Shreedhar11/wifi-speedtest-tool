"""
cli.py
======

Interactive CLI testing loop for the Wi-Fi Speedtest Tool.

Handles: survey setup, per-AP SSID selection, speed testing with retry
logic, retest capability, session save/resume, AP notes, and live
dashboard launch.
"""

from __future__ import annotations

import getpass
import itertools
import json
import logging
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .config import (
    AUTH_TYPES, CONNECT_RETRIES, DEFAULT_ITERATIONS, DEFAULT_PORT,
    RETRY_DELAY_SECONDS, SESSION_FILE, Thresholds,
)
from .dashboard.app import launch_dashboard
from .db.models import init_db
from .db.queries import (
    delete_results_for_ap_ssid,
    get_results_for_ap, insert_result, upsert_ap_note,
)
from .speedtest_runner import run_speedtest
from .wifi.factory import get_wifi_handler

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Session persistence (crash-recovery)
# ---------------------------------------------------------------------------

def _save_session(path: Path, data: dict) -> None:
    """Write session state to a JSON file for resume capability."""
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    logger.debug("Session saved to %s", path)


def _load_session(path: Path) -> dict | None:
    """Load a saved session, or return None if not found."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


# ---------------------------------------------------------------------------
# Input helpers
# ---------------------------------------------------------------------------

def _prompt(msg: str, default: str = "") -> str:
    """Prompt with an optional default value shown in brackets."""
    suffix = f" [{default}]" if default else ""
    val = input(f"  {msg}{suffix}: ").strip()
    return val if val else default


def _prompt_int(msg: str, default: int) -> int:
    """Prompt for an integer with a default."""
    while True:
        raw = _prompt(msg, str(default))
        try:
            return int(raw)
        except ValueError:
            print("    [!] Please enter a valid number.")


def _prompt_choice(msg: str, options: list[str]) -> str:
    """Prompt the user to pick from a list of options."""
    while True:
        raw = _prompt(msg).upper()
        if raw in [o.upper() for o in options]:
            return raw
        print(f"    [!] Invalid choice. Options: {', '.join(options)}")


# ---------------------------------------------------------------------------
# Phase 2 — SSID Profile Configuration
# ---------------------------------------------------------------------------

def _do_scan(wifi_handler) -> list[str]:
    """Run a Wi-Fi scan and return visible SSIDs."""
    print()
    
    spinner = itertools.cycle(['|', '/', '-', '\\'])
    stop_spinner = False
    
    def spin():
        while not stop_spinner:
            sys.stdout.write(f"\r  Scanning for nearby SSIDs... {next(spinner)}")
            sys.stdout.flush()
            time.sleep(0.1)
            
    t = threading.Thread(target=spin)
    t.start()

    try:
        ssids = wifi_handler.scan_ssids()
    except Exception as exc:
        logger.warning("Failed to scan SSIDs: %s", exc)
        ssids = []
    finally:
        stop_spinner = True
        t.join()
        sys.stdout.write("\r  Scanning for nearby SSIDs... Done.  \n")
        sys.stdout.flush()
        
    return ssids


def _collect_credentials(auth_type: str) -> dict[str, str | None]:
    """Prompt for credentials based on the authentication type."""
    creds: dict[str, str | None] = {}
    if auth_type == "PSK":
        creds["password"] = getpass.getpass("  Password: ")
    elif auth_type == "PEAP":
        creds["username"] = _prompt("Username")
        creds["password"] = getpass.getpass("  Password: ")
    elif auth_type == "EAP-TLS":
        creds["cert_path"] = _prompt("Client certificate path")
        creds["ca_cert_path"] = _prompt("CA certificate path (optional)")
        creds["identity"] = _prompt("Identity / CN (optional)")
    # Enterprise-Existing requires no credentials, uses OS cache
    return creds


def _create_single_profile(name: str) -> dict[str, Any]:
    """Prompt for Auth Type and Credentials for a given SSID."""
    print("  Auth Type:")
    for k, v in AUTH_TYPES.items():
        print(f"    [{k}] {v}")
    auth_num = _prompt_int("Select", 1)
    auth_type = AUTH_TYPES.get(auth_num, "Open")

    creds = _collect_credentials(auth_type)

    return {
        "ssid": name,
        "auth_type": auth_type,
        "credentials": creds,
    }

def _print_profile_summary(profiles: list[dict]) -> None:
    """Print a summary of all configured SSID profiles."""
    if not profiles:
        return
    print("\n  --- Configured Profiles ---")
    for idx, p in enumerate(profiles, 1):
        print(f"    {idx}. {p['ssid']} ({p['auth_type']})")
    print()


def _configure_ssid_profiles(wifi_handler) -> list[dict[str, Any]]:
    """Interactively build SSID profiles via a scan-driven loop.

    The user can keep adding profiles until they press [D] Done.
    Duplicate SSIDs are prevented.  The scan is cached and can be
    refreshed with [S] Re-scan.
    """
    profiles: list[dict] = []
    configured_names: set[str] = set()

    # Initial scan (cached)
    visible_ssids = _do_scan(wifi_handler)

    while True:
        print("\n  ═══ SSID Profile Setup ═══")
        _print_profile_summary(profiles)

        # Display available SSIDs
        if visible_ssids:
            print("  Available SSIDs:")
            for idx, s in enumerate(visible_ssids, 1):
                tag = " (already configured)" if s in configured_names else ""
                print(f"    [{idx}] {s}{tag}")
        else:
            print("  (No SSIDs found — use [M] Manual entry or [S] Re-scan)")

        print("    [M] Manual entry")
        print("    [S] Re-scan for SSIDs")
        print("    [D] Done — move to testing")

        raw = _prompt("Select").strip()

        # --- [D] Done --------------------------------------------------------
        if raw.upper() == "D":
            if not profiles:
                print("    [!] You must configure at least one SSID profile.")
                continue
            break

        # --- [S] Re-scan -----------------------------------------------------
        if raw.upper() == "S":
            visible_ssids = _do_scan(wifi_handler)
            continue

        # --- [M] Manual entry ------------------------------------------------
        if raw.upper() == "M":
            name = _prompt("Enter SSID Name")
        else:
            # --- Numeric selection -------------------------------------------
            try:
                idx = int(raw)
                if 1 <= idx <= len(visible_ssids):
                    name = visible_ssids[idx - 1]
                    print(f"  Selected: {name}")
                else:
                    print("    [!] Invalid selection.")
                    continue
            except ValueError:
                print("    [!] Invalid input. Enter a number, M, S, or D.")
                continue

        # --- Validate --------------------------------------------------------
        if not name:
            print("    [!] SSID name cannot be empty.")
            continue

        if name in configured_names:
            print(f"    [!] '{name}' is already configured. Skipping duplicate.")
            continue

        profile = _create_single_profile(name)
        profiles.append(profile)
        configured_names.add(name)
        print(f"    [+] Profile saved: {name} ({profile['auth_type']})")

    return profiles


def _collect_thresholds() -> Thresholds:
    """Prompt user for pass/fail thresholds with sensible defaults."""
    print("\n  --- Pass / Fail Thresholds ---")
    print("  (Press Enter to accept defaults, type 'none' to disable a check)")

    t = Thresholds()

    raw = _prompt("Min Download (Mbps)", str(t.min_download_mbps))
    t.min_download_mbps = None if raw.lower() == "none" else float(raw)

    raw = _prompt("Min Upload (Mbps)", "none")
    t.min_upload_mbps = None if raw.lower() == "none" else float(raw)

    raw = _prompt("Max Ping (ms)", str(t.max_ping_ms))
    t.max_ping_ms = None if raw.lower() == "none" else float(raw)

    raw = _prompt("Min RSSI (dBm)", str(t.min_rssi_dbm))
    t.min_rssi_dbm = None if raw.lower() == "none" else float(raw)

    return t


# ---------------------------------------------------------------------------
# Per-AP testing
# ---------------------------------------------------------------------------

def _select_single_ssid(
    wifi_handler, 
    ssid_configs: list[dict], 
    session_path: Path, 
    session_data: dict
) -> dict | None:
    """Present SSIDs for testing, with options to scan or add new ones on the fly."""
    visible_ssids = _do_scan(wifi_handler)
    configured_names = {cfg["ssid"] for cfg in ssid_configs}
    
    # Filter visible SSIDs that are NOT already configured
    unconfigured_visible = [s for s in visible_ssids if s not in configured_names]
    
    print("\n  Which SSID to test at this AP?")
    
    # List 1: Configured Profiles (always show, even if not currently visible)
    print("  Configured Profiles:")
    idx = 1
    options_map = {}
    
    for cfg in ssid_configs:
        print(f"    [{idx}] {cfg['ssid']} ({cfg['auth_type']})")
        options_map[str(idx)] = ("configured", cfg)
        idx += 1
        
    # List 2: Other Visible SSIDs (not configured)
    if unconfigured_visible:
        print("\n  Other Visible SSIDs:")
        for s in unconfigured_visible:
            print(f"    [{idx}] {s}")
            options_map[str(idx)] = ("visible", s)
            idx += 1

    print("\n    [N] Add new SSID profile manually")
    print("    [S] Re-scan for SSIDs")

    raw = _prompt("Select").strip().upper()
    
    if raw == "S":
        return _select_single_ssid(wifi_handler, ssid_configs, session_path, session_data)
        
    if raw == "N":
        name = _prompt("Enter SSID Name")
        if not name: return None
        if name in configured_names:
            print(f"    [!] '{name}' is already configured.")
            return next(cfg for cfg in ssid_configs if cfg["ssid"] == name)
            
        profile = _create_single_profile(name)
        ssid_configs.append(profile)
        _save_session(session_path, session_data)
        print(f"    [+] Profile saved: {name}")
        return profile

    if raw in options_map:
        item_type, item_data = options_map[raw]
        if item_type == "configured":
            return item_data
        elif item_type == "visible":
            name = item_data
            print(f"\n  Let's configure '{name}' first.")
            profile = _create_single_profile(name)
            ssid_configs.append(profile)
            _save_session(session_path, session_data)
            print(f"    [+] Profile saved: {name}")
            return profile

    print("    [!] Invalid selection.")
    return None


def _test_ssid_at_ap(
    wifi_handler,
    ssid_cfg: dict,
    ap_label: str,
    survey_name: str,
    iterations: int,
    thresholds: Thresholds,
    db_path: str,
) -> list[dict]:
    """Run speed tests for a single SSID at a single AP.

    Returns the list of result dicts that were inserted.
    """
    ssid = ssid_cfg["ssid"]
    auth_type = ssid_cfg["auth_type"]
    creds = ssid_cfg.get("credentials", {})
    results = []

    for iteration in range(1, iterations + 1):
        print(f"\n    [{ssid}] Iteration {iteration}/{iterations}", end="")

        # --- Connect with retry logic ---
        connected = False
        for attempt in range(1, CONNECT_RETRIES + 1):
            try:
                connected = wifi_handler.connect(
                    ssid, auth_type, **creds,
                )
                if connected:
                    break
            except Exception as exc:
                logger.error("Connect attempt %d failed: %s", attempt, exc)

            if attempt < CONNECT_RETRIES:
                print(f" (retry {attempt}...)", end="", flush=True)
                time.sleep(RETRY_DELAY_SECONDS)

        if not connected:
            print(" [X] CONNECTION FAILED")
            error_result = _build_result(
                survey_name, ap_label, ssid, auth_type, iteration,
                metadata={}, speedtest={}, status="ERROR",
            )
            insert_result(db_path, error_result)
            results.append(error_result)
            continue

        # --- Gather metadata ---
        try:
            meta = wifi_handler.get_wifi_metadata()
            meta_dict = meta.to_dict()
        except Exception as exc:
            logger.error("Metadata collection failed: %s", exc)
            meta_dict = {}

        # --- Run speed test ---
        try:
            st_result = run_speedtest()
        except Exception as exc:
            logger.error("Speed test failed: %s", exc)
            st_result = {"status": "ERROR"}

        # --- Evaluate status ---
        combined = {**meta_dict, **st_result}
        if st_result.get("status") == "ERROR":
            status = "ERROR"
        else:
            status = thresholds.evaluate(combined)

        # --- Build and insert result ---
        result = _build_result(
            survey_name, ap_label, ssid, auth_type, iteration,
            metadata=meta_dict, speedtest=st_result, status=status,
        )
        insert_result(db_path, result)
        results.append(result)

        # --- Console output ---
        dl = result.get("download_mbps") or 0
        ul = result.get("upload_mbps") or 0
        ping = result.get("ping_ms") or 0
        rssi = result.get("rssi_dbm")
        rssi_str = f"{rssi} dBm" if rssi is not None else "N/A"
        status_icon = "[OK]" if status == "PASS" else ("[X]" if status == "FAIL" else "[!]")

        print(f"  {status_icon}  DL {dl:.1f}  UL {ul:.1f}  Ping {ping:.0f}ms  RSSI {rssi_str}")

        # --- Disconnect & cleanup ---
        try:
            wifi_handler.disconnect()
            wifi_handler.cleanup_profile(ssid)
        except Exception as exc:
            logger.warning("Cleanup error: %s", exc)

    return results


def _build_result(
    survey_name, ap_label, ssid, auth_type, iteration,
    metadata, speedtest, status,
) -> dict:
    """Assemble a flat result dict for DB insertion."""
    return {
        "survey_name": survey_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ap_label": ap_label,
        "ssid": ssid,
        "auth_type": auth_type,
        "bssid": metadata.get("bssid"),
        "rssi_dbm": metadata.get("rssi_dbm"),
        "channel": metadata.get("channel"),
        "band": metadata.get("band"),
        "iteration": iteration,
        "download_mbps": speedtest.get("download_mbps"),
        "upload_mbps": speedtest.get("upload_mbps"),
        "ping_ms": speedtest.get("ping_ms"),
        "status": status,
    }
# ---------------------------------------------------------------------------
# Phase 4 — Post-Test Menu
# ---------------------------------------------------------------------------

_EXIT_SENTINEL = "__EXIT__"
_NEXT_AP_SENTINEL = "__NEXT_AP__"


def _show_ap_results(db_path: str, survey_name: str, ap_label: str) -> None:
    """Print the current results table for an AP."""
    ap_results = get_results_for_ap(db_path, survey_name, ap_label)
    if not ap_results:
        print(f"\n  (No results yet for {ap_label})")
        return
    print(f"\n  --- Results for {ap_label} ---")
    for r in ap_results:
        dl = r.get("download_mbps") or 0
        ul = r.get("upload_mbps") or 0
        ping = r.get("ping_ms") or 0
        icon = "[OK]" if r["status"] == "PASS" else ("[X]" if r["status"] == "FAIL" else "[!]")
        print(f"    {icon} {r['ssid']:20s} Iter {r['iteration']}  "
              f"DL {dl:7.1f}  UL {ul:7.1f}  Ping {ping:5.0f}ms  [{r['status']}]")


def _post_test_menu(
    wifi_handler,
    ssid_cfg: dict,
    ap_label: str,
    survey_name: str,
    iterations: int,
    thresholds: Thresholds,
    db_path: str,
) -> str:
    """Show the post-test menu and act on the user's choice.

    Returns
    -------
    str
        ``'C'`` — continue to next SSID at this AP
        ``'A'`` — move to the next AP
        ``_EXIT_SENTINEL`` — save and exit the programme
    """
    while True:
        _show_ap_results(db_path, survey_name, ap_label)

        print("\n  Options:")
        print("    [C] Continue — test another SSID at this AP")
        print("    [A] Next AP  — move to a new access point")
        print("    [R] Retest   — re-run this SSID at this AP")
        print("    [N] Note     — add / edit a note for this AP")
        print("    [E] Exit     — save all results and quit")

        choice = _prompt("Select", "C").upper()

        if choice == "C":
            return "C"

        elif choice == "A":
            return "A"

        elif choice == "E":
            return _EXIT_SENTINEL

        elif choice == "N":
            note = _prompt("Note for this AP")
            if note:
                upsert_ap_note(db_path, survey_name, ap_label, note)
                print(f"    [+] Note saved for {ap_label}.")

        elif choice == "R":
            print(f"\n    Retesting {ssid_cfg['ssid']} at {ap_label}...")
            print("    (Removing old results for this SSID)")
            delete_results_for_ap_ssid(
                db_path, survey_name, ap_label, ssid_cfg["ssid"],
            )
            _test_ssid_at_ap(
                wifi_handler, ssid_cfg, ap_label,
                survey_name, iterations, thresholds, db_path,
            )
            # After retest, loop back to show updated results + menu

        else:
            print("    [!] Invalid choice.")


# ---------------------------------------------------------------------------
# Exit / completion helpers
# ---------------------------------------------------------------------------

def _save_and_exit(
    session_path: Path,
    survey_name: str,
    ssid_configs: list[dict],
    iterations: int,
    thresholds: Thresholds,
    completed_aps: set[str],
    port: int,
) -> None:
    """Persist session and print exit information."""
    _save_session(session_path, {
        "survey_name": survey_name,
        "ssids": ssid_configs,
        "iterations": iterations,
        "thresholds": thresholds.to_dict(),
        "completed_aps": list(completed_aps),
        "started_at": datetime.now(timezone.utc).isoformat(),
    })
    _print_survey_complete(completed_aps, port)


def _print_survey_complete(completed_aps: set[str], port: int) -> None:
    """Print the survey-complete banner."""
    print("\n" + "=" * 60)
    print(f"  [OK] Survey ended. {len(completed_aps)} AP(s) tested.")
    print(f"  [*] Dashboard: http://localhost:{port}")
    print(f"  [*] Export CSV: http://localhost:{port}/export/csv")
    print("  Press Ctrl+C to stop the dashboard and exit.")
    print("=" * 60)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run(db_path: str | None = None, port: int = DEFAULT_PORT) -> None:
    """Run the interactive Wi-Fi speedtest survey.

    Implements the 4-phase workflow:
      Phase 1 — Global session initialisation (survey name)
      Phase 2 — SSID profile configuration (scan → credentials → loop)
      Phase 3 — Global test parameters (iterations, thresholds)
      Phase 4 — Testing execution loop (per-AP, per-SSID with post-test menu)
    """
    db_path = db_path or config.DB_NAME
    session_path = Path(SESSION_FILE)

    print("=" * 60)
    print("  Wi-Fi Speedtest Tool v1.0.0")
    print("=" * 60)

    # --- Detect OS and get Wi-Fi handler ---
    try:
        wifi_handler = get_wifi_handler()
    except Exception as exc:
        print(f"\n  [X] {exc}")
        return

    # --- Check for resumable session ---
    saved = _load_session(session_path)
    if saved:
        print(f"\n  [>] Found saved session: \"{saved.get('survey_name', '?')}\"")
        print(f"     Completed APs: {', '.join(saved.get('completed_aps', []))}")
        resume = _prompt("Resume this session? (Y/N)", "Y").upper()
        if resume == "Y":
            survey_name = saved["survey_name"]
            ssid_configs = saved["ssids"]
            iterations = saved["iterations"]
            thresholds = Thresholds.from_dict(saved.get("thresholds", {}))
            completed_aps = set(saved.get("completed_aps", []))
            print(f"\n  [OK] Resumed session \"{survey_name}\"")
        else:
            saved = None

    if not saved:
        # ===== Phase 1 — Survey name =====
        print()
        survey_name = _prompt("Survey name (e.g. 'Bldg-A Floor-3 April-2026')",
                              f"Survey {datetime.now().strftime('%Y-%m-%d %H%M')}")

        # ===== Phase 2 — SSID Profile Configuration =====
        ssid_configs = _configure_ssid_profiles(wifi_handler)
        if not ssid_configs:
            print("\n  [!] No SSID profiles configured. Exiting.")
            return

        # ===== Phase 3 — Global Test Parameters =====
        print("\n" + "=" * 60)
        print("  Phase 3 — Global Test Parameters")
        print("=" * 60)
        iterations = _prompt_int("Iterations per SSID per AP", DEFAULT_ITERATIONS)
        thresholds = _collect_thresholds()
        completed_aps: set[str] = set()

    # --- Initialise database ---
    init_db(db_path)
    print(f"\n  [DB] Database: {db_path}")

    # --- Launch dashboard in background ---
    print(f"\n  [*] Starting live dashboard on port {port}...")
    launch_dashboard(db_path, port=port, survey_name=survey_name)
    print(f"  [*] Dashboard: http://localhost:{port}")

    # --- Save initial session ---
    session_data = {
        "survey_name": survey_name,
        "ssids": ssid_configs,
        "iterations": iterations,
        "thresholds": thresholds.to_dict(),
        "completed_aps": list(completed_aps),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_session(session_path, session_data)

    # ===== Phase 4 — Testing Execution Loop =====
    print("\n" + "=" * 60)
    print("  Phase 4 — Testing Execution Loop")
    print("  Enter AP names to begin testing. Type 'done' to finish.")
    print("=" * 60)

    exit_requested = False

    while not exit_requested:
        # --- 4a. AP Identification ---
        print()
        ap_label = _prompt("AP Name (or 'done' to finish)")

        if ap_label.lower() == "done":
            break

        if not ap_label:
            print("    [!] AP name cannot be empty.")
            continue

        if ap_label in completed_aps:
            redo = _prompt(
                f"AP '{ap_label}' was already tested. Test again? (Y/N)", "N"
            ).upper()
            if redo != "Y":
                continue

        # --- 4b. Per-SSID testing loop at this AP ---
        while True:
            # Update session_data completed_aps just in case
            session_data["completed_aps"] = list(completed_aps)
            
            ssid_cfg = _select_single_ssid(wifi_handler, ssid_configs, session_path, session_data)
            if ssid_cfg is None:
                continue  # Invalid selection — retry

            # --- 4c. Run the speed test ---
            print(f"\n  Testing {ssid_cfg['ssid']} × {iterations} iterations at {ap_label}")
            _test_ssid_at_ap(
                wifi_handler, ssid_cfg, ap_label,
                survey_name, iterations, thresholds, db_path,
            )

            # --- 4d. Post-test menu ---
            action = _post_test_menu(
                wifi_handler, ssid_cfg, ap_label,
                survey_name, iterations, thresholds, db_path,
            )

            if action == "C":
                # Continue — pick another SSID for this AP
                continue
            elif action == "A":
                # Next AP — break inner loop
                break
            elif action == _EXIT_SENTINEL:
                exit_requested = True
                break

        # Mark AP complete and save session
        completed_aps.add(ap_label)
        _save_session(session_path, {
            "survey_name": survey_name,
            "ssids": ssid_configs,
            "iterations": iterations,
            "thresholds": thresholds.to_dict(),
            "completed_aps": list(completed_aps),
            "started_at": datetime.now(timezone.utc).isoformat(),
        })

    # ===== Survey complete =====
    _print_survey_complete(completed_aps, port)

    # Clean up session file on successful completion
    if session_path.exists():
        session_path.unlink()
        logger.info("Removed session file (survey complete).")

    # Keep the main thread alive for the dashboard
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n  Goodbye!")
