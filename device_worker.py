"""Asynchronous agent-device CLI runner, device discovery, and command builders."""

from __future__ import annotations

import json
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


@dataclass(frozen=True)
class DeviceInfo:
    """Device entry returned by `agent-device devices --json`."""

    id: str
    name: str
    platform: str
    kind: str
    booted: bool
    model: str = ""
    os_version: str = ""

    @property
    def display_label(self) -> str:
        state = "연결됨" if self.booted else "꺼짐"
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


def prepare_subprocess_argv(argv: list[str], platform: str | None = None) -> list[str]:
    """Wrap Windows .cmd/.bat shims via cmd.exe /c without using shell=True."""
    if (platform or sys.platform) == "win32" and argv and argv[0].lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", *argv]
    return argv


def resolve_agent_device_bin() -> str | None:
    """Find the agent-device executable across env, PATH, npm (Windows), and nvm."""
    env_bin = os.environ.get("AGENT_DEVICE_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin

    found = shutil.which("agent-device")
    if found:
        return found

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            npm_dir = Path(appdata) / "npm"
            for name in ("agent-device.cmd", "agent-device.exe", "agent-device"):
                candidate = npm_dir / name
                if candidate.is_file():
                    return str(candidate)

    nvm_dir = Path.home() / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        candidates = sorted(nvm_dir.glob("*/bin/agent-device"), reverse=True)
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


def _subprocess_env(bin_path: str) -> dict[str, str]:
    env = os.environ.copy()
    # Keep symlink's own directory (e.g. ~/.nvm/.../bin) so shebang `env node` finds node.
    bin_dir = str(Path(bin_path).parent)
    current_path = env.get("PATH", "")
    if bin_dir not in current_path.split(os.pathsep):
        env["PATH"] = f"{bin_dir}{os.pathsep}{current_path}" if current_path else bin_dir
    return env


def parse_devices_json(raw: str) -> list[DeviceInfo]:
    """Parse `agent-device devices --json` stdout, sorting booted devices first."""
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not payload.get("success"):
        raise ValueError("devices --json 응답이 올바르지 않음")

    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("devices"), list):
        raise ValueError("devices 목록 필드가 없음")

    devices: list[DeviceInfo] = []
    for item in data["devices"]:
        if not isinstance(item, dict):
            continue
        dev_id = item.get("id")
        name = item.get("name")
        platform = item.get("platform")
        if not isinstance(dev_id, str) or not isinstance(name, str) or not isinstance(platform, str):
            continue
        devices.append(
            DeviceInfo(
                id=dev_id,
                name=name,
                platform=platform,
                kind=str(item.get("kind") or "device"),
                booted=bool(item.get("booted", False)),
                model=str(item.get("model") or ""),
                os_version=str(item.get("osVersion") or ""),
            )
        )

    devices.sort(key=lambda d: (not d.booted, d.kind != "device", d.name))
    return devices


def session_name_for_device(device: DeviceInfo) -> str:
    """Return a deterministic agent-device session name scoped to a specific device id."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", device.id).strip("-")
    return f"remote-{slug}" if slug else "remote-default"


def _target_flags(device: DeviceInfo) -> list[str]:
    flags = ["--platform", device.platform]
    if device.platform in {"ios", "apple", "macos"}:
        flags.extend(["--udid", device.id])
    else:
        flags.extend(["--serial", device.id])
    flags.extend(["--session", session_name_for_device(device)])
    return flags


def build_snapshot_command(bin_path: str, device: DeviceInfo) -> list[str]:
    """Build interactive JSON snapshot command for a target device."""
    return [bin_path, "snapshot", "-i", "--json", *_target_flags(device)]


def build_ensure_session_command(bin_path: str, device: DeviceInfo) -> list[str]:
    """Build target-only `open` command to initialize a session without switching apps."""
    return [bin_path, "open", *_target_flags(device)]


def is_session_not_found(stderr: str, stdout: str) -> bool:
    """Return True when agent-device fails due to missing active session."""
    combined = f"{stderr}\n{stdout}"
    return "SESSION_NOT_FOUND" in combined or "No active session" in combined


def is_session_bound_mismatch(stderr: str, stdout: str) -> bool:
    """Return True when a session is bound to a different device or stale port."""
    combined = f"{stderr}\n{stdout}"
    return "already bound to" in combined


def run_agent_command(
    bin_path: str,
    argv: list[str],
    device: DeviceInfo | None,
    timeout_sec: float,
    *,
    allow_session_recovery: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Execute an agent-device CLI command, recovering missing or stale-bound sessions."""
    env = _subprocess_env(bin_path)
    flags = subprocess_creation_flags()
    proc = subprocess.run(
        prepare_subprocess_argv(argv),
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=env,
        creationflags=flags,
        check=False,
    )
    if proc.returncode != 0 and device is not None:
        mismatch = is_session_bound_mismatch(proc.stderr, proc.stdout)
        missing = allow_session_recovery and is_session_not_found(proc.stderr, proc.stdout)
        if mismatch:
            subprocess.run(
                prepare_subprocess_argv(
                    [bin_path, "close", "--session", session_name_for_device(device)]
                ),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=env,
                creationflags=flags,
                check=False,
            )
        if mismatch or missing:
            open_proc = subprocess.run(
                prepare_subprocess_argv(build_ensure_session_command(bin_path, device)),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=env,
                creationflags=flags,
                check=False,
            )
            if open_proc.returncode == 0:
                proc = subprocess.run(
                    prepare_subprocess_argv(argv),
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    env=env,
                    creationflags=flags,
                    check=False,
                )
    return proc


def build_double_tap_command(bin_path: str, x: int, y: int, device: DeviceInfo) -> list[str]:
    """Build a double-tap press command at dynamic coordinates for 10s video seek."""
    return [bin_path, "press", str(x), str(y), "--double-tap", *_target_flags(device)]


def _extract_valid_rect(node: object) -> tuple[int, int, int, int] | None:
    if not isinstance(node, dict):
        return None
    rect = node.get("rect")
    if not isinstance(rect, dict):
        return None
    x = rect.get("x")
    y = rect.get("y")
    w = rect.get("width")
    h = rect.get("height")
    if (
        isinstance(x, (int, float))
        and isinstance(y, (int, float))
        and isinstance(w, (int, float))
        and isinstance(h, (int, float))
        and w > 0
        and h > 0
    ):
        return (int(x), int(y), int(w), int(h))
    return None


def resolve_seek_point_from_snapshot(raw_json: str, direction: str) -> tuple[int, int]:
    """Compute left/right double-tap (x, y) from watch_player rect or screen viewport."""
    if direction not in {"back", "forward"}:
        raise ValueError(f"unsupported seek direction: {direction}")

    x_ratio = 0.25 if direction == "back" else 0.75
    fallback = (int(1080 * x_ratio), 398)

    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return fallback

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return fallback

    nodes = data.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            ident = str(node.get("identifier") or "")
            label = str(node.get("label") or "")
            if "watch_player" in ident or label in {"동영상 플레이어", "Video player"}:
                rect = _extract_valid_rect(node)
                if rect:
                    rx, ry, rw, rh = rect
                    return (rx + int(rw * x_ratio), ry + int(rh * 0.5))

    viewport = data.get("viewport")
    if isinstance(viewport, dict):
        vw = viewport.get("width")
        vh = viewport.get("height")
        if isinstance(vw, (int, float)) and isinstance(vh, (int, float)) and vw > 0 and vh > 0:
            return (int(vw * x_ratio), int(vh * 0.5))

    return fallback


def build_command(bin_path: str, action: RemoteAction, device: DeviceInfo) -> list[str]:
    """Build an argv list for a single remote control action."""
    target = _target_flags(device)

    if action.kind == "hardware":
        if len(action.args) != 1:
            raise ValueError("hardware action expects 1 key name")
        return [bin_path, "hardware-button", action.args[0], *target]

    if action.kind == "nav":
        if len(action.args) != 1 or action.args[0] not in {"back", "home", "app-switcher"}:
            raise ValueError(f"unsupported nav action: {action.args}")
        return [bin_path, action.args[0], *target]

    if action.kind == "swipe":
        if len(action.args) != 4:
            raise ValueError("swipe action expects 4 coordinates")
        return [
            bin_path,
            "swipe",
            *action.args,
            "--no-post-gesture-stabilization",
            *target,
        ]

    if action.kind == "tap":
        if len(action.args) != 2:
            raise ValueError("tap action expects 2 coordinates")
        return [bin_path, "press", *action.args, *target]

    if action.kind == "open":
        if len(action.args) != 1:
            raise ValueError("open action expects 1 package/app id")
        return [bin_path, "open", action.args[0], *target]

    raise ValueError(f"unknown action kind: {action.kind}")


class _RefreshRequest:
    pass


class _StopRequest:
    pass


class CommandQueueWorker(QThread):
    """Serial background worker executing device discovery and remote actions."""

    devices_loaded = pyqtSignal(list, str)
    command_started = pyqtSignal(str)
    command_finished = pyqtSignal(bool, str)
    action_succeeded = pyqtSignal(str)

    def __init__(self, timeout_sec: float = 10.0) -> None:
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

    def _handle_refresh(self) -> None:
        bin_path = resolve_agent_device_bin()
        if not bin_path:
            self.devices_loaded.emit([], "agent-device 실행 파일을 찾지 못함")
            return

        try:
            proc = run_agent_command(
                bin_path,
                [bin_path, "devices", "--json"],
                None,
                self._timeout_sec,
                allow_session_recovery=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.devices_loaded.emit([], f"기기 조회 실패: {exc}")
            return

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[-1]
            self.devices_loaded.emit([], f"기기 조회 오류: {err}")
            return

        try:
            devices = parse_devices_json(proc.stdout)
        except (json.JSONDecodeError, ValueError) as exc:
            self.devices_loaded.emit([], f"기기 응답 파싱 실패: {exc}")
            return

        self.devices_loaded.emit(devices, "")

    def _handle_action(self, action: RemoteAction, device: DeviceInfo) -> None:
        bin_path = resolve_agent_device_bin()
        if not bin_path:
            self.command_finished.emit(False, "agent-device 실행 파일을 찾지 못함")
            return

        self.command_started.emit(action.label)
        try:
            if action.kind == "seek":
                if len(action.args) != 1:
                    raise ValueError("seek action expects 1 direction")
                snap = run_agent_command(
                    bin_path,
                    build_snapshot_command(bin_path, device),
                    device,
                    self._timeout_sec,
                    allow_session_recovery=True,
                )
                if snap.returncode != 0:
                    detail = (snap.stderr or snap.stdout or f"exit {snap.returncode}").strip().splitlines()
                    msg = detail[0] if detail else f"exit {snap.returncode}"
                    self.command_finished.emit(False, f"{action.label} 오류: {msg}")
                    return
                sx, sy = resolve_seek_point_from_snapshot(snap.stdout, action.args[0])
                argv = build_double_tap_command(bin_path, sx, sy, device)
            else:
                argv = build_command(bin_path, action, device)

            proc = run_agent_command(
                bin_path,
                argv,
                device,
                self._timeout_sec,
                allow_session_recovery=(action.kind != "open"),
            )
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
