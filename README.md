# Wi-Fi Speedtest Tool

A modular, production-ready Python CLI application for structured Wi-Fi speed testing across multiple access points (APs) with a **live browser-based dashboard**.

Built for network field engineers performing floor-level AP surveys.

---

## Features

- **Multi-SSID Testing** — Configure multiple SSIDs (Open, PSK, EAP-TLS, PEAP) and select which to test at each AP
- **Live Dashboard** — Real-time browser dashboard launches at the start and auto-refreshes every 10 seconds
- **Retest Capability** — Retest a specific SSID or all SSIDs at any AP if results are unsatisfactory
- **Session Resume** — Crash-recovery: resume a survey exactly where you left off
- **Configurable Thresholds** — Set pass/fail criteria (min download, max ping, min RSSI)
- **AP Notes** — Add free-text notes per AP for site-survey context
- **Survey Management** — Name surveys and view historical data side by side
- **CSV Export** — One-click export from the dashboard
- **Cross-Platform** — Windows (`netsh wlan`) and macOS (`networksetup`/`airport`)
- **SQLite Storage** — All data in a local SQLite database (no CSV during testing)

---

## Prerequisites

- **Python 3.10+** (3.12 recommended)
- **uv** — fast Python package manager
- **Administrator/sudo** privileges (required for Wi-Fi profile management)

---

## Installation

### 1. Install `uv`

**Windows (PowerShell as Admin):**
```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**macOS / Linux:**
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Verify installation:
```bash
uv --version
```

### 2. Clone or download this project

```bash
cd "d:\CODING\WIFi Speedtest Tool"
```

### 3. Create virtual environment and install dependencies

```bash
# uv will auto-detect pyproject.toml and set up everything
uv sync
```

This command:
- Creates a `.venv` virtual environment
- Installs Python 3.12 if needed
- Installs all dependencies (`speedtest-cli`, `fastapi`, `uvicorn`, `jinja2`)

---

## Usage

### Run the full survey tool

```bash
uv run python -m wifi_speedtest
```

Or using the console script:
```bash
uv run wifi-speedtest
```

**Run as Administrator** (Windows) or with **sudo** (macOS) for Wi-Fi profile management:
```powershell
# Windows: open PowerShell as Administrator, then:
uv run python -m wifi_speedtest
```

### CLI workflow

1. **Name your survey** (e.g., "Building-A Floor-3 April-2026")
2. **Configure SSIDs** — enter SSID names, auth types, and credentials
3. **Set thresholds** — minimum download speed, maximum ping, minimum RSSI
4. **Dashboard auto-launches** in your browser
5. **Walk to each AP** — enter a label, select which SSIDs to test
6. **Review results** — after each AP, retest or add notes as needed
7. **Type `done`** — survey completes, dashboard stays running

### View historical data (dashboard only)

```bash
uv run python -m wifi_speedtest --dashboard-only
```

Filter to a specific survey:
```bash
uv run python -m wifi_speedtest --dashboard-only --survey "Building-A Floor-3"
```

### CLI options

| Flag | Description | Default |
|------|-------------|---------|
| `--db-path PATH` | SQLite database file path | `wifi_speedtest.db` |
| `--port PORT` | Dashboard server port | `8000` |
| `--dashboard-only` | Launch dashboard without running tests | — |
| `--survey NAME` | Filter dashboard to a specific survey | All surveys |
| `--version` | Show version and exit | — |

---

## Dashboard

The live dashboard is accessible at `http://localhost:8000` and includes:

- **Summary cards** — Total APs, pass rate, average download/upload/ping/RSSI
- **AP status overview** — Color-coded badges (green/yellow/red) per AP
- **Sortable data table** — Click column headers to sort
- **AP filter** — Dropdown to filter by specific AP
- **CSV export** — Download button for all results
- **Auto-refresh** — Polls for new data every 10 seconds

---

## Project Structure

```
WIFi Speedtest Tool/
├── pyproject.toml                      # Dependencies & project config
├── .python-version                     # Python version pin
├── README.md
├── src/
│   └── wifi_speedtest/
│       ├── __init__.py                 # Package metadata
│       ├── __main__.py                 # Entry point + logging + argparse
│       ├── cli.py                      # Interactive testing loop
│       ├── config.py                   # Constants & Thresholds dataclass
│       ├── speedtest_runner.py         # speedtest-cli wrapper
│       ├── db/
│       │   ├── models.py              # SQLite schema & init
│       │   └── queries.py             # CRUD + CSV export
│       ├── wifi/
│       │   ├── base.py                # Abstract WifiHandler
│       │   ├── windows.py             # Windows netsh implementation
│       │   ├── macos.py               # macOS implementation
│       │   └── factory.py             # OS-detection factory
│       └── dashboard/
│           ├── app.py                 # FastAPI server
│           ├── templates/
│           │   └── index.html         # Dashboard template
│           └── static/
│               ├── style.css          # Dark theme styles
│               └── script.js          # Polling + interactivity
```

---

## Troubleshooting

### "Access denied" or permission errors
Run the tool as **Administrator** (Windows) or with **sudo** (macOS). Wi-Fi profile creation requires elevated privileges.

### Speed test fails or times out
- Ensure the Wi-Fi connection is active before the speed test runs
- Check your internet connectivity
- The tool will mark failed tests as `ERROR` and continue

### Dashboard not loading
- Check that port 8000 is not in use: `netstat -an | findstr 8000`
- Use `--port 9000` to try a different port

### Resume not working
- The session file (`wifi_speedtest_session.json`) is saved in the current directory
- Make sure you run the tool from the same directory

---

## Logs

All activity is logged to `wifi_speedtest.log` in the current directory with DEBUG-level detail. Console output shows INFO and above.

---

## License

MIT
