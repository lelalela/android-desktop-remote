"""Background Android media_session metadata monitor via adb."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from device_worker import DeviceInfo, subprocess_creation_flags


_PACKAGE_RE = re.compile(r"^\s*package=(\S+)")
_STATE_RE = re.compile(r"state=PlaybackState\s*\{state=([A-Z_]+)\(")
_DESC_RE = re.compile(r"metadata:\s*size=\d+,\s*description=(.+)$")
_SESSIONS_STACK_RE = re.compile(r"Sessions Stack\s*-\s*have\s+\d+\s+sessions:")


@dataclass(frozen=True)
class MediaTrack:
    """Active or paused media session metadata extracted from dumpsys."""

    package: str
    state: str
    title: str
    artist: str = ""

    @property
    def display_text(self) -> str:
        prefix = "▶ " if self.state == "PLAYING" else "⏸ "
        if self.artist and self.artist != self.title:
            return f"{prefix}{self.title} — {self.artist}"
        return f"{prefix}{self.title}"


def _parse_description(desc: str) -> tuple[str, str]:
    parts = [p.strip() for p in desc.split(",")]
    meaningful = [p for p in parts if p and p.lower() != "null"]
    if not meaningful:
        return "", ""
    title = meaningful[0]
    artist = meaningful[1] if len(meaningful) >= 2 and meaningful[1] != title else ""
    return title, artist


def parse_media_sessions(raw: str) -> MediaTrack | None:
    """Parse `adb shell dumpsys media_session` output and return the best track."""
    lines = raw.splitlines()
    start_idx = 0
    for idx, line in enumerate(lines):
        if _SESSIONS_STACK_RE.search(line):
            start_idx = idx + 1
            break

    sessions: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    for line in lines[start_idx:]:
        pkg_match = _PACKAGE_RE.match(line)
        if pkg_match:
            if current is not None:
                sessions.append(current)
            current = {"package": pkg_match.group(1), "state": "", "title": "", "artist": ""}
            continue

        if current is None:
            continue

        state_match = _STATE_RE.search(line)
        if state_match:
            current["state"] = state_match.group(1)
            continue

        desc_match = _DESC_RE.search(line)
        if desc_match:
            title, artist = _parse_description(desc_match.group(1))
            current["title"] = title
            current["artist"] = artist

    if current is not None:
        sessions.append(current)

    candidates = [s for s in sessions if s["title"] or s["state"] == "PLAYING"]
    if not candidates:
        return None

    def priority(sess: dict[str, str]) -> tuple[int, int]:
        has_title = 0 if sess["title"] else 1
        state = sess["state"]
        if state == "PLAYING":
            state_rank = 0
        elif state in {"PAUSED", "BUFFERING", "CONNECTING"}:
            state_rank = 1
        else:
            state_rank = 2
        return (state_rank if sess["title"] else state_rank + 3, has_title)

    best = min(candidates, key=priority)
    title = best["title"] or best["package"].split(".")[-1]
    return MediaTrack(
        package=best["package"],
        state=best["state"] or "UNKNOWN",
        title=title,
        artist=best["artist"],
    )


def resolve_adb_bin() -> str | None:
    """Locate adb binary across PATH, Windows Android SDK, and Linux standard path."""
    found = shutil.which("adb")
    if found:
        return found
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            sdk_adb = Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
            if sdk_adb.is_file():
                return str(sdk_adb)
        return None
    fallback = Path("/usr/bin/adb")
    return str(fallback) if fallback.is_file() else None


class MediaMonitorWorker(QThread):
    """Polls active Android media metadata at a fixed interval without blocking UI."""

    media_updated = pyqtSignal(object)

    def __init__(self, interval_sec: float = 2.5, timeout_sec: float = 3.0) -> None:
        super().__init__()
        self._interval_sec = interval_sec
        self._timeout_sec = timeout_sec
        self._lock = threading.Lock()
        self._device: DeviceInfo | None = None
        self._polling_enabled = True
        self._stop_flag = False
        self._wake_event = threading.Event()

    def set_device(self, device: DeviceInfo | None) -> None:
        """Update target device and wake worker for immediate refresh."""
        with self._lock:
            self._device = device
        self._wake_event.set()

    def set_polling_enabled(self, enabled: bool) -> None:
        """Pause polling while widget is hidden in tray."""
        with self._lock:
            self._polling_enabled = enabled
        if enabled:
            self._wake_event.set()

    def trigger_refresh(self) -> None:
        """Request an immediate out-of-cycle metadata poll."""
        self._wake_event.set()

    def stop(self) -> None:
        """Request clean shutdown of the polling thread."""
        with self._lock:
            self._stop_flag = True
        self._wake_event.set()
        self.wait(2000)

    def run(self) -> None:
        while True:
            with self._lock:
                if self._stop_flag:
                    return
                device = self._device
                enabled = self._polling_enabled

            if enabled and device and device.booted and device.platform == "android":
                track = self._poll_device(device)
                self.media_updated.emit(track)
            elif not device or not device.booted:
                self.media_updated.emit(None)

            self._wake_event.wait(self._interval_sec)
            self._wake_event.clear()

    def _poll_device(self, device: DeviceInfo) -> MediaTrack | None:
        adb_bin = resolve_adb_bin()
        if not adb_bin:
            return None
        try:
            proc = subprocess.run(
                [adb_bin, "-s", device.id, "shell", "dumpsys", "media_session"],
                capture_output=True,
                text=True,
                timeout=self._timeout_sec,
                creationflags=subprocess_creation_flags(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

        if proc.returncode != 0:
            return None
        return parse_media_sessions(proc.stdout)
