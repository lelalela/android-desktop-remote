"""Preset configuration loader with safe built-in defaults."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple


DEFAULT_TAP_CENTER: Tuple[int, int] = (540, 1109)

DEFAULT_SWIPES: dict[str, Tuple[int, int, int, int]] = {
    "up": (540, 1500, 540, 700),
    "down": (540, 700, 540, 1500),
    "left": (850, 1170, 230, 1170),
    "right": (230, 1170, 850, 1170),
}


@dataclass(frozen=True)
class AppPreset:
    """Quick-launch application preset."""

    label: str
    package: str


DEFAULT_APPS: Tuple[AppPreset, ...] = (
    AppPreset(label="YouTube", package="app.morphe.android.youtube"),
    AppPreset(label="YT Music", package="app.morphe.android.apps.youtube.music"),
    AppPreset(label="계산기", package="com.sec.android.app.popupcalculator"),
)


@dataclass(frozen=True)
class RemotePresets:
    """Validated preset bundle loaded from presets.json or defaults."""

    apps: Tuple[AppPreset, ...]
    tap_center: Tuple[int, int]
    swipes: dict[str, Tuple[int, int, int, int]]
    warning: str | None = None


def _parse_int_tuple(value: object, expected_len: int) -> Tuple[int, ...] | None:
    if not isinstance(value, list) or len(value) != expected_len:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in value):
        return None
    return tuple(value)


def resolve_presets_path(
    explicit_path: Path | None = None,
    *,
    frozen: bool | None = None,
    executable: str | None = None,
) -> Path:
    """Resolve presets.json, preferring an external file next to a frozen executable."""
    if explicit_path is not None:
        return explicit_path

    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if is_frozen:
        exe_path = executable or sys.executable
        external = Path(exe_path).resolve().parent / "presets.json"
        if external.is_file():
            return external

    return Path(__file__).resolve().parent / "presets.json"


def load_presets(path: Path | None = None) -> RemotePresets:
    """Load remote presets from JSON, falling back to built-in defaults on error."""
    target = resolve_presets_path(path)
    if not target.exists():
        return RemotePresets(
            apps=DEFAULT_APPS,
            tap_center=DEFAULT_TAP_CENTER,
            swipes=dict(DEFAULT_SWIPES),
            warning=f"{target.name} 없음 — 기본 프리셋 사용",
        )

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return RemotePresets(
            apps=DEFAULT_APPS,
            tap_center=DEFAULT_TAP_CENTER,
            swipes=dict(DEFAULT_SWIPES),
            warning=f"프리셋 파싱 실패 ({exc}) — 기본값 사용",
        )

    if not isinstance(raw, dict):
        return RemotePresets(
            apps=DEFAULT_APPS,
            tap_center=DEFAULT_TAP_CENTER,
            swipes=dict(DEFAULT_SWIPES),
            warning="프리셋 루트가 객체가 아님 — 기본값 사용",
        )

    apps: list[AppPreset] = []
    for item in raw.get("apps", []):
        if (
            isinstance(item, dict)
            and isinstance(item.get("label"), str)
            and isinstance(item.get("package"), str)
            and item["label"].strip()
            and item["package"].strip()
        ):
            apps.append(AppPreset(label=item["label"].strip(), package=item["package"].strip()))
    resolved_apps = tuple(apps) if apps else DEFAULT_APPS

    tap_parsed = _parse_int_tuple(raw.get("tap_center"), 2)
    tap_center = (tap_parsed[0], tap_parsed[1]) if tap_parsed else DEFAULT_TAP_CENTER

    swipes = dict(DEFAULT_SWIPES)
    raw_swipes = raw.get("swipes")
    if isinstance(raw_swipes, dict):
        for direction in DEFAULT_SWIPES:
            coords = _parse_int_tuple(raw_swipes.get(direction), 4)
            if coords:
                swipes[direction] = (coords[0], coords[1], coords[2], coords[3])

    return RemotePresets(apps=resolved_apps, tap_center=tap_center, swipes=swipes)
