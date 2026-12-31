"""Wireless ADB discovery, port scanning, and connection helpers."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from device_worker import resolve_adb_bin, subprocess_creation_flags


_NMAP_PORT_RE = re.compile(r"^(\d+)/tcp\s+open\b", re.MULTILINE)
_ADB_DEVICE_LINE_RE = re.compile(r"^(\S+)\s+(device|offline|unauthorized)\b")
_PAIRING_CODE_RE = re.compile(r"^\d{6}$")
_MDNS_ENDPOINT_RE = re.compile(r"(\S+)\s+(_adb-tls-(?:pairing|connect)\._tcp)\s+(\S+):(\d+)")


def default_state_path() -> Path:
    """Return per-user state file path for storing last used wireless IP."""
    return Path.home() / ".config" / "phone-remote" / "state.json"


def load_last_ip(path: Path | None = None) -> str:
    """Load saved wireless ADB IP address, returning empty string if missing or invalid."""
    target = path or default_state_path()
    if not target.is_file():
        return ""
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    ip = data.get("last_wireless_ip")
    return ip.strip() if isinstance(ip, str) else ""


def save_last_ip(ip: str, path: Path | None = None) -> None:
    """Persist last used wireless ADB IP address best-effort."""
    target = path or default_state_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"last_wireless_ip": ip.strip()}
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass


def validate_ip(raw: str) -> str | None:
    """Validate an IPv4/IPv6 address string and return normalized value or None."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return None


def validate_pairing_code(raw: str) -> str | None:
    """Validate a 6-digit Android wireless debugging pairing code."""
    cleaned = re.sub(r"[\s-]+", "", raw.strip())
    if _PAIRING_CODE_RE.fullmatch(cleaned):
        return cleaned
    return None


def parse_mdns_ports(mdns_output: str, ip: str, service_type: str) -> list[int]:
    """Extract port numbers advertised by `adb mdns services` matching `ip` and `service_type`."""
    ports: list[int] = []
    for line in mdns_output.splitlines():
        match = _MDNS_ENDPOINT_RE.search(line)
        if not match:
            continue
        _name, svc, host, raw_port = match.groups()
        if svc == service_type and host == ip:
            port = int(raw_port)
            if port not in ports:
                ports.append(port)
    return ports


def extract_ip_from_serial(serial: str) -> str | None:
    """Extract IP address if a device serial uses `ip:port` format."""
    if ":" not in serial:
        return None
    host, _sep, port = serial.rpartition(":")
    if not port.isdigit():
        return None
    return validate_ip(host.strip("[]"))


def find_connected_serial(adb_devices_output: str, ip: str) -> str | None:
    """Return the active `ip:port` serial if `adb devices` already shows it in `device` state."""
    for line in adb_devices_output.splitlines():
        match = _ADB_DEVICE_LINE_RE.match(line.strip())
        if not match:
            continue
        serial, state = match.group(1), match.group(2)
        if state != "device":
            continue
        if serial == ip or serial.startswith(f"{ip}:"):
            return serial
    return None


def find_stale_serials(adb_devices_output: str, ip: str) -> list[str]:
    """Return offline/unauthorized `ip:port` entries for `ip` so disconnect can target exact ports."""
    stale: list[str] = []
    for line in adb_devices_output.splitlines():
        match = _ADB_DEVICE_LINE_RE.match(line.strip())
        if not match:
            continue
        serial, state = match.group(1), match.group(2)
        if state == "device":
            continue
        if serial == ip or serial.startswith(f"{ip}:"):
            stale.append(serial)
    return stale


def parse_nmap_open_ports(nmap_output: str) -> list[int]:
    """Extract open TCP port numbers from nmap output."""
    ports: list[int] = []
    for raw_port in _NMAP_PORT_RE.findall(nmap_output):
        port = int(raw_port)
        if port not in ports:
            ports.append(port)
    return ports


async def _probe_port(
    sem: asyncio.Semaphore, ip: str, port: int, timeout_sec: float
) -> int | None:
    async with sem:
        try:
            conn = asyncio.open_connection(ip, port)
            _reader, writer = await asyncio.wait_for(conn, timeout=timeout_sec)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            return port
        except (OSError, asyncio.TimeoutError):
            return None


def scan_ports_python(
    ip: str, start_port: int = 30000, end_port: int = 49999, timeout_sec: float = 0.25
) -> list[int]:
    """Pure-Python async TCP port scan fallback when nmap is unavailable."""

    async def _runner() -> list[int]:
        sem = asyncio.Semaphore(300)
        tasks = [
            _probe_port(sem, ip, port, timeout_sec)
            for port in range(start_port, end_port + 1)
        ]
        results = await asyncio.gather(*tasks)
        return [p for p in results if p is not None]

    return asyncio.run(_runner())


def scan_wireless_adb_ports(ip: str) -> list[int]:
    """Scan Android wireless debugging port range (30000-49999)."""
    nmap_bin = shutil.which("nmap")
    if nmap_bin:
        try:
            proc = subprocess.run(
                [nmap_bin, "-p", "30000-49999", "--open", "-T4", "--min-rate", "5000", ip],
                capture_output=True,
                text=True,
                timeout=20.0,
                creationflags=subprocess_creation_flags(),
                check=False,
            )
            if proc.returncode == 0:
                return parse_nmap_open_ports(proc.stdout)
        except (OSError, subprocess.TimeoutExpired):
            pass

    return scan_ports_python(ip)


def _safe_disconnect(adb: str, target: str, flags: int) -> None:
    try:
        subprocess.run(
            [adb, "disconnect", target],
            capture_output=True,
            text=True,
            timeout=4.0,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _discover_mdns_ports(adb: str, ip: str, service_type: str, flags: int) -> list[int]:
    try:
        proc = subprocess.run(
            [adb, "mdns", "services"],
            capture_output=True,
            text=True,
            timeout=2.0,
            creationflags=flags,
            check=False,
        )
        if proc.returncode == 0:
            return parse_mdns_ports(proc.stdout, ip, service_type)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return []


def _merge_candidate_ports(primary: list[int], scanned: list[int], skip: set[int] | None = None) -> list[int]:
    seen = set(skip or ())
    merged: list[int] = []
    for port in (*primary, *scanned):
        if port not in seen:
            seen.add(port)
            merged.append(port)
    return merged


def connect_wireless_adb(
    ip_raw: str,
    adb_bin: str | None = None,
    *,
    skip_ports: set[int] | None = None,
) -> tuple[bool, str]:
    """Find open wireless debugging port on `ip_raw` and connect via `adb connect`."""
    ip = validate_ip(ip_raw)
    if not ip:
        return False, "올바른 IP 주소를 입력해 (예: 172.30.1.98)"

    adb = adb_bin or resolve_adb_bin()
    if not adb:
        return False, "adb 실행 파일을 찾지 못함"

    flags = subprocess_creation_flags()
    try:
        devices_proc = subprocess.run(
            [adb, "devices"],
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"adb devices 실행 실패: {exc}"

    existing = find_connected_serial(devices_proc.stdout, ip)
    if existing:
        return True, f"이미 연결됨: {existing}"

    # Clear stale/offline wireless sessions (exact ip:port) before scanning.
    for stale_serial in find_stale_serials(devices_proc.stdout, ip):
        _safe_disconnect(adb, stale_serial, flags)

    mdns_ports = _discover_mdns_ports(adb, ip, "_adb-tls-connect._tcp", flags)
    scanned_ports = scan_wireless_adb_ports(ip)
    ports = _merge_candidate_ports(mdns_ports, scanned_ports, skip=skip_ports)
    if not ports:
        return False, f"{ip}에서 열린 무선 디버깅 포트(30000~49999)를 찾지 못함"

    for port in ports:
        target = f"{ip}:{port}"
        try:
            conn_proc = subprocess.run(
                [adb, "connect", target],
                capture_output=True,
                text=True,
                timeout=3.0,
                creationflags=flags,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            _safe_disconnect(adb, target, flags)
            continue

        out = f"{conn_proc.stdout}\n{conn_proc.stderr}".lower()
        if conn_proc.returncode == 0 and ("connected to" in out or "already connected" in out):
            if "failed" not in out and "cannot connect" not in out:
                try:
                    verify_proc = subprocess.run(
                        [adb, "devices"],
                        capture_output=True,
                        text=True,
                        timeout=4.0,
                        creationflags=flags,
                        check=False,
                    )
                    if find_connected_serial(verify_proc.stdout, ip):
                        return True, f"무선 ADB 연결됨: {target}"
                except (OSError, subprocess.TimeoutExpired):
                    pass
                _safe_disconnect(adb, target, flags)

    tried = ", ".join(str(p) for p in ports)
    return False, f"연결 실패 (발견 포트: {tried}) — 무선 디버깅/페어링 상태 확인"


def pair_and_connect_wireless_adb(
    ip_raw: str,
    code_raw: str,
    adb_bin: str | None = None,
) -> tuple[bool, str]:
    """Scan for the pairing port on `ip_raw`, run `adb pair`, then connect automatically."""
    ip = validate_ip(ip_raw)
    if not ip:
        return False, "올바른 IP 주소를 입력해 (예: 172.30.1.98)"

    code = validate_pairing_code(code_raw)
    if not code:
        return False, "6자리 숫자 페어링 코드를 입력해"

    adb = adb_bin or resolve_adb_bin()
    if not adb:
        return False, "adb 실행 파일을 찾지 못함"

    flags = subprocess_creation_flags()
    mdns_ports = _discover_mdns_ports(adb, ip, "_adb-tls-pairing._tcp", flags)
    scanned_ports = scan_wireless_adb_ports(ip)
    ports = _merge_candidate_ports(mdns_ports, scanned_ports)
    if not ports:
        return False, f"{ip}에서 열린 페어링 포트를 찾지 못함"

    paired_port: int | None = None
    for port in ports:
        target = f"{ip}:{port}"
        try:
            pair_proc = subprocess.run(
                [adb, "pair", target, code],
                capture_output=True,
                text=True,
                timeout=3.5,
                creationflags=flags,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue

        out = f"{pair_proc.stdout}\n{pair_proc.stderr}".lower()
        if pair_proc.returncode == 0 and "successfully paired" in out:
            paired_port = port
            break

    if paired_port is None:
        tried = ", ".join(str(p) for p in ports)
        return False, f"페어링 실패 (코드 확인, 시도 포트: {tried})"

    ok, conn_msg = connect_wireless_adb(ip, adb_bin=adb, skip_ports={paired_port})
    if ok:
        return True, f"페어링({paired_port}) 후 {conn_msg}"
    return False, f"페어링 성공({ip}:{paired_port}), 연결 실패: {conn_msg}"


class WirelessConnectWorker(QThread):
    """Background thread running wireless ADB port scan, optional pairing, and connection."""

    finished_with_result = pyqtSignal(bool, str, str)

    def __init__(self, ip_raw: str, pairing_code: str = "") -> None:
        super().__init__()
        self._ip_raw = ip_raw
        self._pairing_code = pairing_code

    def run(self) -> None:
        if self._pairing_code.strip():
            ok, message = pair_and_connect_wireless_adb(self._ip_raw, self._pairing_code)
        else:
            ok, message = connect_wireless_adb(self._ip_raw)
        normalized = validate_ip(self._ip_raw) or self._ip_raw.strip()
        self.finished_with_result.emit(ok, message, normalized)
