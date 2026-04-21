"""
windows.py
==========

Windows Wi-Fi handler using ``netsh wlan`` commands.

Supports Open, PSK/WPA2-Personal, EAP-TLS, and PEAP-MSCHAPv2.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from ..config import CONNECT_WAIT_SECONDS
from .base import WifiHandler, WifiMetadata

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# XML profile templates (abbreviated for clarity, full WPA2 compliant)
# ---------------------------------------------------------------------------

_PROFILE_OPEN = """\
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{name}</name>
    <SSIDConfig><SSID><name>{ssid}</name></SSID></SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>manual</connectionMode>
    <MSM><security><authEncryption>
        <authentication>open</authentication>
        <encryption>none</encryption>
        <useOneX>false</useOneX>
    </authEncryption></security></MSM>
</WLANProfile>"""

_PROFILE_PSK = """\
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{name}</name>
    <SSIDConfig><SSID><name>{ssid}</name></SSID></SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>manual</connectionMode>
    <MSM><security>
        <authEncryption>
            <authentication>WPA2PSK</authentication>
            <encryption>AES</encryption>
            <useOneX>false</useOneX>
        </authEncryption>
        <sharedKey>
            <keyType>passPhrase</keyType>
            <protected>false</protected>
            <keyMaterial>{password}</keyMaterial>
        </sharedKey>
    </security></MSM>
</WLANProfile>"""

_PROFILE_EAP_TLS = """\
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{name}</name>
    <SSIDConfig><SSID><name>{ssid}</name></SSID></SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>manual</connectionMode>
    <MSM><security>
        <authEncryption>
            <authentication>WPA2</authentication>
            <encryption>AES</encryption>
            <useOneX>true</useOneX>
        </authEncryption>
        <OneX xmlns="http://www.microsoft.com/networking/OneX/v1">
            <EAPConfig><EapHostConfig xmlns="http://www.microsoft.com/provisioning/EapHostConfig">
                <EapMethod>
                    <Type xmlns="http://www.microsoft.com/provisioning/EapCommon">13</Type>
                    <VendorId xmlns="http://www.microsoft.com/provisioning/EapCommon">0</VendorId>
                    <VendorType xmlns="http://www.microsoft.com/provisioning/EapCommon">0</VendorType>
                    <AuthorId xmlns="http://www.microsoft.com/provisioning/EapCommon">0</AuthorId>
                </EapMethod>
            </EapHostConfig></EAPConfig>
        </OneX>
    </security></MSM>
</WLANProfile>"""

_PROFILE_PEAP = """\
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{name}</name>
    <SSIDConfig><SSID><name>{ssid}</name></SSID></SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>manual</connectionMode>
    <MSM><security>
        <authEncryption>
            <authentication>WPA2</authentication>
            <encryption>AES</encryption>
            <useOneX>true</useOneX>
        </authEncryption>
        <OneX xmlns="http://www.microsoft.com/networking/OneX/v1">
            <EAPConfig><EapHostConfig xmlns="http://www.microsoft.com/provisioning/EapHostConfig">
                <EapMethod>
                    <Type xmlns="http://www.microsoft.com/provisioning/EapCommon">25</Type>
                    <VendorId xmlns="http://www.microsoft.com/provisioning/EapCommon">0</VendorId>
                    <VendorType xmlns="http://www.microsoft.com/provisioning/EapCommon">0</VendorType>
                    <AuthorId xmlns="http://www.microsoft.com/provisioning/EapCommon">0</AuthorId>
                </EapMethod>
            </EapHostConfig></EAPConfig>
        </OneX>
    </security></MSM>
</WLANProfile>"""


def _run_cmd(cmd: str, timeout: int = 30) -> subprocess.CompletedProcess:
    """Run a shell command, capture output, log failures."""
    logger.debug("CMD> %s", cmd)
    result = subprocess.run(
        cmd, shell=True, capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode != 0:
        logger.warning("Command failed (rc=%d): %s\n%s",
                        result.returncode, cmd, result.stderr.strip())
    return result


def _signal_quality_to_rssi(quality: int) -> float:
    """Convert Windows signal quality (0-100%) to approximate RSSI dBm.
    Formula: dBm = (quality / 2) - 100  (Microsoft spec)."""
    return (quality / 2) - 100


def _channel_to_band(channel: int | None) -> str:
    """Derive Wi-Fi band from channel number."""
    if channel is None:
        return "Unknown"
    if 1 <= channel <= 14:
        return "2.4 GHz"
    if 32 <= channel <= 177:
        return "5 GHz"
    return "6 GHz" if channel > 177 else "Unknown"


class WindowsWifiHandler(WifiHandler):
    """Wi-Fi handler for Windows using ``netsh wlan``."""

    def __init__(self) -> None:
        self._current_profile: str | None = None

    def connect(self, ssid, auth_type, *, password=None, username=None,
                cert_path=None, ca_cert_path=None, identity=None) -> bool:
        if auth_type.upper() == "ENTERPRISE-EXISTING":
            profile_name = ssid
            self._is_existing_profile = True
        else:
            profile_name = f"WST_{ssid}"
            self._is_existing_profile = False
            xml = self._build_profile_xml(profile_name, ssid, auth_type, password=password)
    
            # Write XML to temp file and import
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".xml", delete=False, encoding="utf-8"
                ) as tmp:
                    tmp.write(xml)
                    tmp_path = tmp.name
                add_res = _run_cmd(f'netsh wlan add profile filename="{tmp_path}"')
                if add_res.returncode != 0:
                    logger.error("Failed to add WLAN profile for '%s'.", ssid)
                    return False
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    os.unlink(tmp_path)

        conn_res = _run_cmd(f'netsh wlan connect name="{profile_name}" ssid="{ssid}"')
        if conn_res.returncode != 0:
            logger.error("Failed to connect to '%s'.", ssid)
            return False

        self._current_profile = profile_name
        logger.info("Waiting %ds for connection to '%s'...", CONNECT_WAIT_SECONDS, ssid)
        time.sleep(CONNECT_WAIT_SECONDS)

        meta = self.get_wifi_metadata()
        meta_profile = getattr(meta, "_profile", None)

        # Verify by Profile name (most reliable) or relaxed SSID match
        profile_match = meta_profile and self._current_profile and (self._current_profile.lower() == meta_profile.lower())
        ssid_match = meta.ssid and (ssid.lower() in meta.ssid.lower() or meta.ssid.lower() in ssid.lower())

        if profile_match or ssid_match:
            logger.info("Connected to '%s'.", ssid)
            return True
            
        logger.warning("Verification failed for '%s'. Got SSID: %s, Profile: %s", ssid, meta.ssid, meta_profile)
        return False

    def disconnect(self) -> bool:
        result = _run_cmd("netsh wlan disconnect")
        if result.returncode == 0:
            logger.info("Disconnected from Wi-Fi.")
        return result.returncode == 0

    def get_wifi_metadata(self) -> WifiMetadata:
        result = _run_cmd("netsh wlan show interfaces")
        if result.returncode != 0:
            return WifiMetadata()
        output = result.stdout

        def _extract(pattern):
            m = re.search(pattern, output, re.IGNORECASE | re.MULTILINE)
            return m.group(1).strip() if m else None

        ssid = _extract(r"^\s*SSID\s*:\s*(.+)$")
        bssid = _extract(r"^\s*(?:AP\s+)?BSSID\s*:\s*(.+)$")
        signal_str = _extract(r"^\s*Signal\s*:\s*(\d+)%")
        channel_str = _extract(r"^\s*Channel\s*:\s*(\d+)")
        profile = _extract(r"^\s*Profile\s*:\s*(.+)$")

        rssi = _signal_quality_to_rssi(int(signal_str)) if signal_str else None
        channel = int(channel_str) if channel_str else None
        band = _channel_to_band(channel)

        metadata = WifiMetadata(
            ssid=ssid, bssid=bssid, rssi_dbm=rssi,
            channel=channel, band=band,
        )
        # Store profile internally for verification
        setattr(metadata, "_profile", profile)
        return metadata

    def scan_ssids(self) -> list[str]:
        result = _run_cmd("netsh wlan show networks")
        if result.returncode != 0:
            return []
        
        ssids = set()
        for match in re.finditer(r"^\s*SSID\s+\d+\s*:\s*(.+?)\r?$", result.stdout, re.MULTILINE):
            ssid_name = match.group(1).strip()
            if ssid_name:  # ignore hidden/blank SSIDs
                ssids.add(ssid_name)
        
        return sorted(list(ssids))

    def cleanup_profile(self, ssid: str) -> None:
        if getattr(self, "_is_existing_profile", False):
            logger.info("Keeping pre-configured profile for '%s'.", ssid)
            self._current_profile = None
            return
            
        profile_name = f"WST_{ssid}"
        result = _run_cmd(f'netsh wlan delete profile name="{profile_name}"')
        if result.returncode == 0:
            logger.info("Cleaned up profile '%s'.", profile_name)
        self._current_profile = None

    @staticmethod
    def _build_profile_xml(name, ssid, auth_type, *, password=None) -> str:
        auth = auth_type.upper()
        if auth == "OPEN":
            return _PROFILE_OPEN.format(name=name, ssid=ssid)
        if auth == "PSK":
            if not password:
                raise ValueError("PSK auth requires a password.")
            return _PROFILE_PSK.format(name=name, ssid=ssid, password=password)
        if auth == "EAP-TLS":
            return _PROFILE_EAP_TLS.format(name=name, ssid=ssid)
        if auth == "PEAP":
            return _PROFILE_PEAP.format(name=name, ssid=ssid)
        raise ValueError(f"Unsupported auth type: {auth_type}")
