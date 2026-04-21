"""
macos.py
========

macOS Wi-Fi handler using ``networksetup``, ``airport``, and ``wdutil``.

Supports Open, PSK, EAP-TLS, and PEAP-MSCHAPv2.
On modern macOS (Sonoma+), falls back to ``wdutil`` if ``airport`` is gone.
"""

from __future__ import annotations

import json
import logging
import os
import plistlib
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from ..config import CONNECT_WAIT_SECONDS
from .base import WifiHandler, WifiMetadata

logger = logging.getLogger(__name__)

# Path to the legacy airport binary (may not exist on Sonoma+).
_AIRPORT_BIN = (
    "/System/Library/PrivateFrameworks/Apple80211.framework"
    "/Versions/Current/Resources/airport"
)

_SWIFT_SCAN_SCRIPT = """
import Foundation
import CoreWLAN

let client = CWWiFiClient.shared()
guard let interface = client.interface() else {
    print("[]")
    exit(1)
}

do {
    let networks = try interface.scanForNetworks(withName: nil)
    let ssids = Set(networks.compactMap { $0.ssid }).sorted()
    let jsonData = try JSONSerialization.data(withJSONObject: ssids)
    if let jsonString = String(data: jsonData, encoding: .utf8) {
        print(jsonString)
    } else {
        print("[]")
    }
} catch {
    print("[]")
}
"""


def _run_cmd(cmd: str | list[str], timeout: int = 45) -> subprocess.CompletedProcess:
    """Run a command, capture output, log failures."""
    logger.debug("CMD> %s", cmd if isinstance(cmd, str) else " ".join(cmd))
    try:
        result = subprocess.run(
            cmd, shell=isinstance(cmd, str),
            capture_output=True, text=True, timeout=timeout,
        )
        if result.returncode != 0:
            logger.warning("Command failed (rc=%d): %s\n%s",
                            result.returncode, cmd, result.stderr.strip())
        return result
    except subprocess.TimeoutExpired as e:
        logger.warning("Command timed out after %s seconds: %s", timeout, cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=-1, stdout="", stderr=str(e))


def _get_wifi_interface() -> str:
    """Detect the primary Wi-Fi interface name (usually en0)."""
    result = _run_cmd("networksetup -listallhardwareports")
    if result.returncode == 0:
        # Look for the device line after "Wi-Fi" or "AirPort"
        lines = result.stdout.splitlines()
        for i, line in enumerate(lines):
            if "Wi-Fi" in line or "AirPort" in line:
                for subsequent in lines[i + 1 : i + 4]:
                    m = re.match(r"Device:\s*(\S+)", subsequent)
                    if m:
                        return m.group(1)
    return "en0"  # Fallback


def _channel_to_band(channel: int | None) -> str:
    if channel is None:
        return "Unknown"
    if 1 <= channel <= 14:
        return "2.4 GHz"
    if 32 <= channel <= 177:
        return "5 GHz"
    return "6 GHz" if channel > 177 else "Unknown"


class MacOSWifiHandler(WifiHandler):
    """Wi-Fi handler for macOS."""

    def __init__(self) -> None:
        self._interface = _get_wifi_interface()
        self._profile_id: str | None = None
        logger.info("macOS Wi-Fi interface: %s", self._interface)

    def connect(self, ssid, auth_type, *, password=None, username=None,
                cert_path=None, ca_cert_path=None, identity=None) -> bool:
        auth = auth_type.upper()
        self._is_existing_profile = (auth == "ENTERPRISE-EXISTING")

        if auth == "ENTERPRISE-EXISTING":
            cmd = f'networksetup -setairportnetwork {self._interface} "{ssid}"'
            result = _run_cmd(cmd)
            if result.returncode != 0:
                logger.error("Failed to connect to existing Enterprise network '%s'.", ssid)
                return False
        elif auth in ("OPEN", "PSK"):
            pw_arg = password or ""
            cmd = f'networksetup -setairportnetwork {self._interface} "{ssid}" "{pw_arg}"'
            result = _run_cmd(cmd)
            if result.returncode != 0:
                logger.error("Failed to connect to '%s'.", ssid)
                return False
        elif auth in ("EAP-TLS", "PEAP"):
            logger.warning("Attempting to install 802.1X profile. On modern macOS, this may require manual approval in System Settings.")
            # Generate and install a temporary .mobileconfig profile
            success = self._install_8021x_profile(
                ssid, auth, username=username, password=password,
                cert_path=cert_path, identity=identity,
            )
            if not success:
                return False
        else:
            raise ValueError(f"Unsupported auth type: {auth_type}")

        logger.info("Waiting %ds for connection to '%s'...",
                     CONNECT_WAIT_SECONDS, ssid)
        time.sleep(CONNECT_WAIT_SECONDS)

        meta = self.get_wifi_metadata()
        if meta.ssid and ssid.lower() in meta.ssid.lower():
            logger.info("Connected to '%s'.", ssid)
            return True
        logger.warning("Verification failed for '%s'. Got SSID: %s",
                        ssid, meta.ssid)
        return False

    def disconnect(self) -> bool:
        # Disassociate by turning Wi-Fi off and on
        _run_cmd(f"networksetup -setairportpower {self._interface} off")
        time.sleep(1)
        _run_cmd(f"networksetup -setairportpower {self._interface} on")
        logger.info("Disconnected (power-cycled Wi-Fi).")
        return True

    def get_wifi_metadata(self) -> WifiMetadata:
        """Try airport first, then system_profiler for modern macOS."""
        if os.path.exists(_AIRPORT_BIN):
            return self._metadata_via_airport()
        return self._metadata_via_system_profiler()

    def cleanup_profile(self, ssid: str) -> None:
        if getattr(self, "_is_existing_profile", False):
            logger.info("Keeping pre-configured profile for '%s'.", ssid)
            return

        # Remove preferred network
        _run_cmd(
            f'networksetup -removepreferredwirelessnetwork '
            f'{self._interface} "{ssid}"'
        )
        # Remove mobileconfig profile if one was installed
        if self._profile_id:
            _run_cmd(f'profiles -R -p "{self._profile_id}"')
            logger.info("Removed 802.1X profile '%s'.", self._profile_id)
            self._profile_id = None
        # Remove keychain password entries
        _run_cmd(
            f'security delete-generic-password -l "{ssid}" '
            f'/Library/Keychains/System.keychain 2>/dev/null'
        )
        logger.info("Cleaned up artifacts for '%s'.", ssid)

    def scan_ssids(self) -> list[str]:
        if os.path.exists(_AIRPORT_BIN):
            result = _run_cmd(f"{_AIRPORT_BIN} -s")
            if result.returncode == 0:
                ssids = set()
                # Match everything from start of line up to the MAC address
                for line in result.stdout.splitlines()[1:]:  # skip header
                    m = re.match(r"^\s*(.*?)\s+(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", line)
                    if m:
                        ssid_name = m.group(1).strip()
                        if ssid_name:
                            ssids.add(ssid_name)
                if ssids:
                    return sorted(list(ssids))
        
        # Fallback for modern macOS without airport: use Swift script to access CoreWLAN
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".swift", delete=False, encoding="utf-8") as tmp:
                tmp.write(_SWIFT_SCAN_SCRIPT)
                tmp_path = tmp.name
            
            result = _run_cmd(["swift", tmp_path])
            if result.returncode == 0:
                try:
                    return json.loads(result.stdout.strip())
                except json.JSONDecodeError:
                    logger.warning("Failed to decode JSON from Swift CoreWLAN script.")
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
        
        return []

    # ---- internal helpers ------------------------------------------------

    def _metadata_via_airport(self) -> WifiMetadata:
        result = _run_cmd(f"{_AIRPORT_BIN} -I")
        if result.returncode != 0:
            return WifiMetadata()
        output = result.stdout

        def _extract(key):
            m = re.search(rf"^\s*{key}:\s*(.+)$", output, re.MULTILINE)
            return m.group(1).strip() if m else None

        ssid = _extract("SSID")
        bssid = _extract("BSSID")
        rssi_str = _extract("agrCtlRSSI")
        noise_str = _extract("agrCtlNoise")
        channel_str = _extract("channel")

        rssi = float(rssi_str) if rssi_str else None
        noise = float(noise_str) if noise_str else None
        snr = (rssi - noise) if rssi is not None and noise is not None else None

        channel = None
        if channel_str:
            # channel may be "44" or "44,1" (primary,secondary)
            channel = int(channel_str.split(",")[0])

        return WifiMetadata(
            ssid=ssid, bssid=bssid, rssi_dbm=rssi,
            channel=channel, band=_channel_to_band(channel),
        )

    def _metadata_via_system_profiler(self) -> WifiMetadata:
        """Parse ``system_profiler SPAirPortDataType -json`` output."""
        result = _run_cmd(["system_profiler", "SPAirPortDataType", "-json"])
        if result.returncode != 0:
            logger.warning("system_profiler failed; returning empty metadata.")
            return WifiMetadata()

        try:
            # Find JSON start in case of prepended stderr warnings
            output = result.stdout
            start_idx = output.find('{')
            list_idx = output.find('[')
            if list_idx != -1 and (start_idx == -1 or list_idx < start_idx):
                start_idx = list_idx
            
            if start_idx == -1:
                return WifiMetadata()
                
            data = json.loads(output[start_idx:])
            
            def find_network_info(obj):
                if isinstance(obj, dict):
                    if "spairport_current_network_information" in obj:
                        return obj["spairport_current_network_information"]
                    for v in obj.values():
                        res = find_network_info(v)
                        if res: return res
                elif isinstance(obj, list):
                    for item in obj:
                        res = find_network_info(item)
                        if res: return res
                return None
            
            net_info = find_network_info(data)
            if not net_info:
                return WifiMetadata()
                
            ssid = net_info.get("spairport_network_name")
            bssid = net_info.get("spairport_network_mac_address")
            channel_str = str(net_info.get("spairport_network_channel", ""))
            
            channel = None
            band = "Unknown"
            if channel_str:
                m = re.match(r"^(\d+)", channel_str)
                if m:
                    channel = int(m.group(1))
                    band = _channel_to_band(channel)

            signal_noise = str(net_info.get("spairport_network_signal_noise", ""))
            rssi = None
            noise = None
            snr = None
            if signal_noise:
                parts = [p.replace(" dBm", "").strip() for p in signal_noise.split("/")]
                if len(parts) >= 1 and parts[0].strip("-").isdigit():
                    rssi = -float(parts[0].strip("-"))
                if len(parts) >= 2 and parts[1].strip("-").isdigit():
                    noise = -float(parts[1].strip("-"))
                if rssi is not None and noise is not None:
                    snr = rssi - noise
            
            return WifiMetadata(
                ssid=ssid, bssid=bssid, rssi_dbm=rssi,
                channel=channel, band=band,
            )
            
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning(f"Error parsing system_profiler JSON: {e}")
            return WifiMetadata()

    def _install_8021x_profile(self, ssid, auth, *, username=None,
                                password=None, cert_path=None,
                                identity=None) -> bool:
        """Generate a .mobileconfig and install it via ``profiles``."""
        profile_uuid = str(uuid.uuid4())
        payload_uuid = str(uuid.uuid4())
        self._profile_id = f"com.wst.{ssid.replace(' ', '_')}"

        # Build EAP client config
        eap_type = 13 if auth == "EAP-TLS" else 25  # 25 = PEAP

        wifi_payload = {
            "PayloadType": "com.apple.wifi.managed",
            "PayloadUUID": payload_uuid,
            "PayloadIdentifier": f"{self._profile_id}.wifi",
            "PayloadVersion": 1,
            "SSID_STR": ssid,
            "EncryptionType": "WPA2",
            "EAPClientConfiguration": {
                "AcceptEAPTypes": [eap_type],
            },
        }
        if auth == "PEAP" and username and password:
            wifi_payload["EAPClientConfiguration"]["UserName"] = username
            wifi_payload["EAPClientConfiguration"]["UserPassword"] = password

        profile = {
            "PayloadType": "Configuration",
            "PayloadUUID": profile_uuid,
            "PayloadIdentifier": self._profile_id,
            "PayloadVersion": 1,
            "PayloadDisplayName": f"WST - {ssid}",
            "PayloadContent": [wifi_payload],
        }

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".mobileconfig", delete=False, mode="wb",
            ) as tmp:
                plistlib.dump(profile, tmp)
                tmp_path = tmp.name

            result = _run_cmd(f'profiles -I -F "{tmp_path}"')
            if result.returncode != 0:
                logger.error("Failed to install 802.1X profile for '%s'.", ssid)
                return False
            logger.info("Installed 802.1X profile for '%s'.", ssid)
            return True
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
