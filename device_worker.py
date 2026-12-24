"""Asynchronous pure-adb CLI runner, device discovery, and command builders."""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PyQt6.QtCore import QThread, pyqtSignal


ActionKind = Literal["hardware", "nav", "swipe", "tap", "open", "seek"]

_KEYEVENTS: dict[str, str] = {
    "media-play-pause": "85",
    "media-next": "87",
    "media-previous": "88",
    "volume-up": "24",
    "volume-down": "25",
    "mute": "164",
    "back": "4",
    "home": "3",
    "app-switcher": "187",
}

_CUR_SIZE_RE = re.compile(r"\bcur=(\d+)x(\d+)\b")
_PHYSICAL_SIZE_RE = re.compile(r"Physical size:\s*(\d+)x(\d+)")
_ADB_MODEL_RE = re.compile(r"\bmodel:(\S+)")


@dataclass(frozen=True)
class DeviceInfo:
    """Device entry returned by `adb devices -l`."""

    id: str
    name: str
    platform: str
    kind: str
    booted: bool
    model: str = ""
    os_version: str = ""

    @property
    def display_label(self) -> str:
        state = "연결됨" if self.booted else "오프라인"
        return f"{self.name} ({self.id}) [{state}]"


@dataclass(frozen=True)
class RemoteAction:
    """Typed UI action queued for execution against a target device."""

    kind: ActionKind
    label: str
    args: tuple[str, ...]


def subprocess_creation_flags(platform: str | None = None) -> int:
    """Return CREATE_NO_WINDOW on Windows to prevent console window flashing."""
    if (platform or sys.platform) == "win32":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def resolve_adb_bin() -> str | None:
    """Locate adb binary across env, PATH, Windows Android SDK, and Linux standard path."""
    env_bin = os.environ.get("ADB_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin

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


def parse_adb_devices(raw: str) -> list[DeviceInfo]:
    """Parse `adb devices -l` output, sorting online devices first."""
    devices: list[DeviceInfo] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("List of devices"):
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if state not in {"device", "offline", "unauthorized"}:
            continue

        model_match = _ADB_MODEL_RE.search(stripped)
        model = model_match.group(1).replace("_", " ") if model_match else serial
        kind = "emulator" if serial.startswith("emulator-") else "device"
        devices.append(
            DeviceInfo(
                id=serial,
                name=model,
                platform="android",
                kind=kind,
                booted=(state == "device"),
                model=model,
            )
        )

    devices.sort(key=lambda d: (not d.booted, d.kind != "device", d.name, d.id))
    return devices


def parse_display_bounds(raw: str) -> tuple[int, int]:
    """Extract current rotated screen dimensions from dumpsys window displays / wm size."""
    cur_match = _CUR_SIZE_RE.search(raw)
    if cur_match:
        w, h = int(cur_match.group(1)), int(cur_match.group(2))
        if w > 0 and h > 0:
            return w, h

    phys_match = _PHYSICAL_SIZE_RE.search(raw)
    if phys_match:
        w, h = int(phys_match.group(1)), int(phys_match.group(2))
        if w > 0 and h > 0:
            return w, h

    return 1080, 2340


def resolve_seek_point(width: int, height: int, direction: str) -> tuple[int, int]:
    """Compute left/right double-tap coordinates for portrait or landscape playback."""
    if direction not in {"back", "forward"}:
        raise ValueError(f"unsupported seek direction: {direction}")
    x_ratio = 0.25 if direction == "back" else 0.75
    y_ratio = 0.17 if width <= height else 0.50
    return int(width * x_ratio), int(height * y_ratio)


def build_double_tap_command(adb_bin: str, x: int, y: int, device: DeviceInfo) -> list[str]:
    """Build an adb shell double-tap command without invoking accessibility helpers."""
    return [adb_bin, "-s", device.id, "shell", f"input tap {x} {y} && input tap {x} {y}"]


def build_command(adb_bin: str, action: RemoteAction, device: DeviceInfo) -> list[str]:
    """Build an `adb` argv list for a single remote control action."""
    base = [adb_bin, "-s", device.id, "shell"]

    if action.kind in {"hardware", "nav"}:
        if len(action.args) != 1 or action.args[0] not in _KEYEVENTS:
            raise ValueError(f"unsupported key action: {action.args}")
        return [*base, "input", "keyevent", _KEYEVENTS[action.args[0]]]

    if action.kind == "swipe":
        if len(action.args) != 4:
            raise ValueError("swipe action expects 4 coordinates")
        return [*base, "input", "swipe", *action.args, "280"]

    if action.kind == "tap":
        if len(action.args) != 2:
            raise ValueError("tap action expects 2 coordinates")
        return [*base, "input", "tap", *action.args]

    if action.kind == "open":
        if len(action.args) != 1:
            raise ValueError("open action expects 1 package name")
        return [
            *base,
            "monkey",
            "-p",
            action.args[0],
            "-c",
            "android.intent.category.LAUNCHER",
            "1",
        ]

    raise ValueError(f"unknown action kind: {action.kind}")


class _RefreshRequest:
    pass


class _StopRequest:
    pass


class CommandQueueWorker(QThread):
    """Serial background worker executing adb discovery and remote actions."""

    devices_loaded = pyqtSignal(list, str)
    command_started = pyqtSignal(str)
    command_finished = pyqtSignal(bool, str)
    action_succeeded = pyqtSignal(str)

    def __init__(self, timeout_sec: float = 8.0) -> None:
        super().__init__()
        self._timeout_sec = timeout_sec
        self._queue: queue.Queue[tuple[RemoteAction, DeviceInfo] | _RefreshRequest | _StopRequest] = (
            queue.Queue()
        )

    def enqueue_refresh(self) -> None:
        """Queue a device discovery refresh."""
        self._queue.put(_RefreshRequest())

    def enqueue_action(self, action: RemoteAction, device: DeviceInfo) -> None:
        """Queue a remote control action for the selected device."""
        self._queue.put((action, device))

    def stop(self) -> None:
        """Request graceful worker thread shutdown."""
        self._queue.put(_StopRequest())
        self.wait(2000)

    def run(self) -> None:
        while True:
            item = self._queue.get()
            if isinstance(item, _StopRequest):
                return
            if isinstance(item, _RefreshRequest):
                self._handle_refresh()
            else:
                action, device = item
                self._handle_action(action, device)

    def _run_adb(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=self._timeout_sec,
            creationflags=subprocess_creation_flags(),
            check=False,
        )

    def _handle_refresh(self) -> None:
        adb_bin = resolve_adb_bin()
        if not adb_bin:
            self.devices_loaded.emit([], "adb 실행 파일을 찾지 못함")
            return

        try:
            proc = self._run_adb([adb_bin, "devices", "-l"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.devices_loaded.emit([], f"기기 조회 실패: {exc}")
            return

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[-1]
            self.devices_loaded.emit([], f"기기 조회 오류: {err}")
            return

        devices = parse_adb_devices(proc.stdout)
        self.devices_loaded.emit(devices, "")

    def _handle_action(self, action: RemoteAction, device: DeviceInfo) -> None:
        adb_bin = resolve_adb_bin()
        if not adb_bin:
            self.command_finished.emit(False, "adb 실행 파일을 찾지 못함")
            return

        self.command_started.emit(action.label)
        try:
            if action.kind == "seek":
                if len(action.args) != 1:
                    raise ValueError("seek action expects 1 direction")
                display_proc = self._run_adb(
                    [adb_bin, "-s", device.id, "shell", "dumpsys window displays"]
                )
                width, height = (
                    parse_display_bounds(display_proc.stdout)
                    if display_proc.returncode == 0
                    else (1080, 2340)
                )
                sx, sy = resolve_seek_point(width, height, action.args[0])
                argv = build_double_tap_command(adb_bin, sx, sy, device)
            else:
                argv = build_command(adb_bin, action, device)

            proc = self._run_adb(argv)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            self.command_finished.emit(False, f"{action.label} 실패: {exc}")
            return

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()
            msg = detail[0] if detail else f"exit {proc.returncode}"
            self.command_finished.emit(False, f"{action.label} 오류: {msg}")
            return

        self.command_finished.emit(True, f"완료: {action.label}")
        self.action_succeeded.emit(action.kind)
