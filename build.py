import os
import subprocess
import sys
from pathlib import Path

def main():
    print("Starting build process for Wi-Fi Speedtest Tool...")
    
    # Ensure pyinstaller is installed
    try:
        import PyInstaller
    except ImportError:
        print("PyInstaller not found. Installing via uv...")
        subprocess.check_call(["uv", "pip", "install", "pyinstaller"])

    # Path to the main entry point
    main_script = Path("run_app.py")
    if not main_script.exists():
        print(f"Error: Could not find main script at {main_script}")
        sys.exit(1)

    # Build the PyInstaller command
    # We use --add-data to bundle the templates and static folders.
    # On Windows, the separator for --add-data is ';'
    sep = ';' if os.name == 'nt' else ':'
    
    cmd = [
        "uv", "run", "pyinstaller",
        "--noconfirm",
        "--onefile",
        "--name", "wifi-speedtest",
        f"--add-data", f"src/wifi_speedtest/dashboard/templates{sep}wifi_speedtest/dashboard/templates",
        f"--add-data", f"src/wifi_speedtest/dashboard/static{sep}wifi_speedtest/dashboard/static",
        str(main_script)
    ]

    print(f"Running command: {' '.join(cmd)}")
    subprocess.check_call(cmd)
    
    print("\nBuild complete!")
    print("The executable is located in the 'dist' folder.")

if __name__ == "__main__":
    main()
