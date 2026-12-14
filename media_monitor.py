"""Background Android media_session metadata monitor via adb."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from device_worker import (
    DeviceInfo,
    _subprocess_env,
    prepare_subprocess_argv,
    resolve_agent_device_bin,
    subprocess_creation_flags,
)


_PACKAGE_RE = re.compile(r"^\s*package=(\S+)")
_STATE_RE = re.compile(r"state=PlaybackState\s*\{state=([A-Z_]+)\(")
_DESC_RE = re.compile(r"metadata:\s*size=\d+,\s*description=(.+)$")
_SESSIONS_STACK_RE = re.compile(r"Sessions Stack\s*-\s*have\s+\d+\s+sessions:")
_MEDIA_BUTTON_SESSION_RE = re.compile(r"Media button session is\s+(\S+)")
_CHANNEL_KO_SUFFIX = "채널로 이동"
_SHORTS_NOISE_PREFIXES = (
    "화면 지우기",
    "오프라인 저장",
    "구독",
    "좋아요",
    "댓글",
    "동영상 공유",
    "공유",
    "리믹스",
    "저장",
    "이 사운드를 사용하는",
    "위로 이동",
    "동영상 음소거",
    "동영상 재생",
    "동영상 일시정지",
    "검색",
    "추가 작업",
    "Edge 패널",
    "최근 앱",
    "뒤로가기",
    "홈",
    "Shorts",
    "알림",
    "내 페이지",
)
_NUMERIC_LABEL_RE = re.compile(r"^[\d,.\s]+$")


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


def is_youtube_media_button_active(raw: str) -> bool:
    """Return True if dumpsys media_session reports a YouTube package as media button session."""
    match = _MEDIA_BUTTON_SESSION_RE.search(raw)
    return bool(match and "youtube" in match.group(1).lower() and "music" not in match.group(1).lower())


def _is_shorts_noise_label(label: str) -> bool:
    if not label or _NUMERIC_LABEL_RE.match(label):
        return True
    if _CHANNEL_KO_SUFFIX in label or "다른 사용자" in label:
        return True
    return any(label.startswith(prefix) for prefix in _SHORTS_NOISE_PREFIXES)


def parse_youtube_snapshot_json(raw: str) -> MediaTrack | None:
    """Extract Shorts video title and channel from `agent-device snapshot -i --json`."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not payload.get("success"):
        return None

    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    bundle_id = str(data.get("appBundleId") or data.get("appName") or "")
    if "youtube" not in bundle_id.lower() or "music" in bundle_id.lower():
        return None

    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        return None

    has_reel = any("reel_recycler" in str(n.get("identifier", "")) for n in nodes if isinstance(n, dict))
    if not has_reel:
        return None

    channel = ""
    channel_idx = -1
    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        label = str(node.get("label") or "").strip()
        if label.endswith(_CHANNEL_KO_SUFFIX):
            channel = label[: -len(_CHANNEL_KO_SUFFIX)].strip()
            channel_idx = idx
            break

    if channel_idx < 0:
        return None

    for node in nodes[channel_idx + 1 :]:
        if not isinstance(node, dict):
            continue
        label = str(node.get("label") or node.get("text") or "").strip()
        if _is_shorts_noise_label(label):
            continue
        rect = node.get("rect")
        if isinstance(rect, dict):
            x = rect.get("x", 0)
            y = rect.get("y", 0)
            if isinstance(x, (int, float)) and x >= 600:
                continue
            if isinstance(y, (int, float)) and y >= 2100:
                continue
        return MediaTrack(
            package=bundle_id,
            state="PLAYING",
            title=label,
            artist=channel,
        )
    return None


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

    def __init__(
        self,
        interval_sec: float = 2.5,
        timeout_sec: float = 3.0,
        snapshot_cooldown_sec: float = 5.0,
    ) -> None:
        super().__init__()
        self._interval_sec = interval_sec
        self._timeout_sec = timeout_sec
        self._snapshot_cooldown_sec = snapshot_cooldown_sec
        self._lock = threading.Lock()
        self._device: DeviceInfo | None = None
        self._polling_enabled = True
        self._stop_flag = False
        self._force_snapshot = False
        self._last_snapshot_at = 0.0
        self._cached_shorts_track: MediaTrack | None = None
        self._wake_event = threading.Event()

    def set_device(self, device: DeviceInfo | None) -> None:
        """Update target device and wake worker for immediate refresh."""
        with self._lock:
            if device != self._device:
                self._cached_shorts_track = None
                self._last_snapshot_at = 0.0
            self._device = device
            self._force_snapshot = True
        self._wake_event.set()

    def set_polling_enabled(self, enabled: bool) -> None:
        """Pause polling while widget is hidden in tray."""
        with self._lock:
            self._polling_enabled = enabled
        if enabled:
            self._wake_event.set()

    def trigger_refresh(self) -> None:
        """Request an immediate out-of-cycle metadata poll."""
        with self._lock:
            self._force_snapshot = True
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

        track = parse_media_sessions(proc.stdout)
        if track and track.state == "PLAYING":
            self._cached_shorts_track = None
            return track

        if is_youtube_media_button_active(proc.stdout):
            shorts_track = self._poll_youtube_shorts(device)
            if shorts_track is not None:
                return shorts_track

        self._cached_shorts_track = None
        return track

    def _poll_youtube_shorts(self, device: DeviceInfo) -> MediaTrack | None:
        with self._lock:
            force = self._force_snapshot
            self._force_snapshot = False

        now = time.monotonic()
        if not force and (now - self._last_snapshot_at) < self._snapshot_cooldown_sec:
            return self._cached_shorts_track

        bin_path = resolve_agent_device_bin()
        if not bin_path:
            return self._cached_shorts_track

        self._last_snapshot_at = now
        try:
            argv = prepare_subprocess_argv(
                [
                    bin_path,
                    "snapshot",
                    "-i",
                    "--json",
                    "--platform",
                    device.platform,
                    "--serial",
                    device.id,
                ]
            )
            snap = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=max(self._timeout_sec, 4.0),
                env=_subprocess_env(bin_path),
                creationflags=subprocess_creation_flags(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return self._cached_shorts_track

        if snap.returncode != 0:
            return self._cached_shorts_track

        parsed = parse_youtube_snapshot_json(snap.stdout)
        self._cached_shorts_track = parsed
        return parsed
