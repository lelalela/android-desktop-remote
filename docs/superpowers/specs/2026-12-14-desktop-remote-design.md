# Desktop Phone Remote (PyQt6 + agent-device) Design Spec

- Date: 2026-12-14
- Workspace: `/home/yjnoh/device-test`
- Target Environment: Linux (KDE Plasma / Wayland), Python 3.14, PyQt6, `agent-device` CLI (`0.22.4+`)

## 1. Goal & Scope

Build a lightweight desktop floating remote control widget with system tray integration that controls a connected Android phone via `agent-device`.

**In Scope**
- Always-on-top compact remote widget (`PyQt6`) toggled from a system tray icon (`QSystemTrayIcon`).
- Universal phone controls: media keys, volume keys, system navigation (`back`, `home`, `app-switcher`), directional swipes, and quick app launch presets.
- Auto-detection of connected (`booted=true`) Android devices via `agent-device devices --json` with manual device selector and refresh.
- Non-blocking command execution via a worker thread queue so the UI never freezes.

**Out of Scope**
- Real-time screen mirroring/streaming (`scrcpy` covers video streaming separately).
- iOS/tvOS-specific remote protocols (`hardware-button` media keys target Android devices).
- Modifying `agent-device` internals or private daemon sockets.

## 2. Architecture & File Layout

```text
/home/yjnoh/device-test/
├── app.py               # Entry point, QApplication setup, tray + widget wiring
├── ui_widget.py         # RemoteWindow (always-on-top mini widget) + RemoteTray
├── device_worker.py     # Pure CLI command builders, device JSON parser, QThread worker queue
├── presets.py           # Preset loader/validator with built-in safe defaults
├── presets.json         # Editable quick-launch apps and swipe coordinate presets
└── tests/
    └── test_remote.py   # Unit tests for command builders, device parsing, and presets
```

### Component Boundaries
1. **`device_worker.py`**
   - Pure functions:
     - `parse_devices_json(raw: str) -> list[DeviceInfo]`: parses `agent-device devices --json`, filtering/sorting booted devices first.
     - `build_command(action: RemoteAction, device: DeviceInfo) -> list[str]`: constructs exact `agent-device` argument vectors (`--platform`, `--serial`).
   - `CommandQueueWorker(QThread)`:
     - Serializes actions in a thread-safe queue (`queue.Queue`) so rapid clicks run in order without blocking the UI thread.
     - Emits signals: `command_started(label)`, `command_finished(ok, message)`, `devices_loaded(list[DeviceInfo], error)`.
     - Enforces a subprocess timeout (default `10s`) to prevent hung ADB calls from stalling the queue forever.

2. **`presets.py` & `presets.json`**
   - Loads `presets.json` from the project directory; falls back cleanly to built-in defaults if missing or malformed (with a status warning rather than crashing).
   - Default apps (verified on target `SM S916N`):
     - YouTube (`app.morphe.android.youtube`)
     - YouTube Music (`app.morphe.android.apps.youtube.music`)
     - Calculator (`com.sec.android.app.popupcalculator`)
   - Default swipe vectors (for 1080x2340 portrait screen, configurable in `presets.json`):
     - Up (Next short/reel): `(540, 1600) -> (540, 500)`
     - Down (Prev short/reel): `(540, 600) -> (540, 1650)`
     - Left: `(850, 1170) -> (230, 1170)`
     - Right: `(230, 1170) -> (850, 1170)`

3. **`ui_widget.py`**
   - `RemoteWindow(QWidget)`:
     - Flags: `Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint` for compact floating behavior on KDE/Wayland without cluttering the taskbar.
     - Layout (compact vertical panel):
       1. Top bar: Device `QComboBox`, Refresh button, Hide-to-Tray button.
       2. Media row: `Prev`, `Play/Pause`, `Next` (`hardware-button media-previous | media-play-pause | media-next`).
       3. Volume row: `Vol -`, `Mute`, `Vol +` (`hardware-button volume-down | mute | volume-up`).
       4. D-Pad / Swipe grid: Up / Down / Left / Right (`swipe x1 y1 x2 y2 --no-post-gesture-stabilization`) with center `Tap` (`press 540 1109`) for Shorts/reel pause-play toggle.
       5. Navigation row: `Back`, `Home`, `Recents` (`back`, `home`, `app-switcher`).
       6. Quick Apps row: buttons generated from `presets.json` (`open <package>`).
       7. Single-line status bar at bottom showing last action result or error.
     - `closeEvent`: hides window to tray (`event.ignore(); self.hide()`) instead of quitting.
   - `RemoteTray(QSystemTrayIcon)`:
     - Left-click / `Trigger` activation toggles `RemoteWindow` visibility.
     - Context menu: Show/Hide Widget, Play/Pause, Next, Vol+, Vol-, Home, Quit (`QApplication.quit()`).

4. **`app.py`**
   - Sets `app.setQuitOnLastWindowClosed(False)`.
   - Generates a crisp programmatic tray/window icon via `QPainter`/`QPixmap` (no external asset dependency).
   - Starts worker thread, triggers initial device discovery, and cleanly shuts down worker thread on `aboutToQuit`.

## 3. Error Handling & Edge Cases

- **No booted device**: Buttons show a clear status error ("연결된 부팅 기기 없음") without spawning failing commands; clicking Refresh re-scans.
- **Wireless ADB IP/port change**: Since `devices --json` is queried on startup and on Refresh, dynamic `ip:port` serials are picked up automatically without editing code.
- **`agent-device` not in PATH**: Uses `os.environ.get("AGENT_DEVICE_BIN")` or `shutil.which("agent-device")`; if missing, surfaces a clear status error without crashing.
- **Wayland window positioning**: Because Wayland restricts programmatic global window coordinates, initial display relies on window manager placement and remembers geometry within Qt constraints; tray toggle remains the primary show/hide mechanism.

## 4. Verification Plan

1. **Automated Unit Tests (`tests/test_remote.py`)**
   - Test `parse_devices_json` with valid booted/unbooted mixed payloads and invalid JSON.
   - Test `build_command` for `hardware-button`, `home`, `back`, `app-switcher`, `swipe` (with `--no-post-gesture-stabilization`), and `open`.
   - Test `load_presets` with valid file, missing file, and corrupted JSON.
2. **Live Integration Check**
   - Verify `agent-device devices --json` detects `SM S916N`.
   - Launch `python3 app.py` under `DISPLAY=:0` / `WAYLAND=wayland-0` (smoke launch check + tray/widget instantiation).
   - Verify real button command dispatch (`hardware-button` or `swipe`) against `SM S916N`.
