"""PyQt6 floating mini remote widget and system tray integration."""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QRect, Qt, QTimer
from PyQt6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QFontMetrics,
    QHideEvent,
    QIcon,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PyQt6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from adb_connector import (
    WirelessConnectWorker,
    extract_ip_from_serial,
    load_last_ip,
    save_last_ip,
)
from device_worker import CommandQueueWorker, DeviceInfo, RemoteAction
from media_monitor import MediaMonitorWorker, MediaTrack
from presets import RemotePresets


WIDGET_STYLESHEET = """
QWidget#RemoteWindow {
    background-color: #181a20;
    color: #f1f3f5;
    border: 1px solid #2e323d;
    border-radius: 10px;
}
QLabel {
    color: #e9ecef;
    font-size: 12px;
}
QLabel#SectionTitle {
    color: #8b949e;
    font-size: 10px;
    font-weight: 600;
    margin-top: 2px;
}
QLabel#StatusBar {
    color: #9ecbff;
    background-color: #111318;
    border-radius: 5px;
    padding: 4px 6px;
    font-size: 11px;
}
QComboBox {
    background-color: #23262f;
    color: #f1f3f5;
    border: 1px solid #343947;
    border-radius: 5px;
    padding: 3px 6px;
    font-size: 11px;
}
QLineEdit {
    background-color: #23262f;
    color: #f1f3f5;
    border: 1px solid #343947;
    border-radius: 5px;
    padding: 3px 6px;
    font-size: 11px;
}
QLineEdit:focus {
    border-color: #3b66a8;
}
QPushButton {
    background-color: #262a34;
    color: #f1f3f5;
    border: 1px solid #343947;
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #323746;
    border-color: #4c566a;
}
QPushButton:pressed {
    background-color: #3d63dd;
}
QPushButton#PrimaryBtn {
    background-color: #2b4c7e;
    border-color: #3b66a8;
}
QPushButton#PrimaryBtn:hover {
    background-color: #365f9e;
}
QPushButton#SmallIconBtn {
    padding: 3px 7px;
    font-size: 11px;
}
"""


def create_remote_icon() -> QIcon:
    """Render a crisp 64x64 remote icon without external image assets."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.setBrush(QColor("#2b4c7e"))
    painter.setPen(QPen(QColor("#8ab4f8"), 2))
    painter.drawRoundedRect(14, 6, 36, 52, 9, 9)

    painter.setBrush(QColor("#f1f3f5"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(26, 16, 12, 12)
    painter.drawRoundedRect(22, 34, 8, 8, 2, 2)
    painter.drawRoundedRect(34, 34, 8, 8, 2, 2)
    painter.drawRoundedRect(24, 46, 16, 4, 2, 2)
    painter.end()

    return QIcon(pixmap)


def should_scroll_text(text_width: int, box_width: int) -> bool:
    """Return True when text overflows available label width and needs marquee scroll."""
    return box_width > 0 and text_width > box_width


class MarqueeLabel(QWidget):
    """Single-line media title bar that stays static when fitting and scrolls left on overflow."""

    _GAP_PX = 40
    _PAD_X = 8
    _TICK_MS = 30
    _PAUSE_TICKS = 40

    def __init__(self, initial_text: str = "재생 중인 미디어 없음") -> None:
        super().__init__()
        self._text = initial_text
        self._active = False
        self._offset = 0
        self._pause_counter = 0
        self._scrolling = False

        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    def text(self) -> str:
        return self._text

    def is_scrolling(self) -> bool:
        return self._scrolling

    def set_track(self, text: str, active: bool) -> None:
        """Update displayed media title; preserve scroll position if text did not change."""
        text_changed = text != self._text
        active_changed = active != self._active
        self._text = text
        self._active = active
        self.setToolTip(text)

        if text_changed:
            self._offset = 0
            self._pause_counter = self._PAUSE_TICKS
            self._recompute_scroll()
            self.update()
        elif active_changed:
            self.update()

    def _text_width(self) -> int:
        return QFontMetrics(self.font()).horizontalAdvance(self._text)

    def _available_width(self) -> int:
        return max(0, self.width() - (self._PAD_X * 2))

    def _recompute_scroll(self) -> None:
        overflow = should_scroll_text(self._text_width(), self._available_width())
        self._scrolling = overflow
        if overflow:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._offset = 0

    def _on_tick(self) -> None:
        if not self._scrolling:
            return
        if self._pause_counter > 0:
            self._pause_counter -= 1
            return

        span = self._text_width() + self._GAP_PX
        if span <= 0:
            return
        self._offset += 1
        if self._offset >= span:
            self._offset = 0
            self._pause_counter = self._PAUSE_TICKS
        self.update()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._recompute_scroll()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        bg = QColor("#111318")
        border = QColor("#365f9e" if self._active else "#2a2f3a")
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 6, 6)

        clip = QRect(self._PAD_X, 0, self._available_width(), self.height())
        painter.setClipRect(clip)

        text_color = QColor("#f1f3f5" if self._active else "#8b949e")
        painter.setPen(text_color)
        fm = QFontMetrics(self.font())
        baseline_y = (self.height() + fm.ascent() - fm.descent()) // 2

        if not self._scrolling:
            painter.drawText(self._PAD_X, baseline_y, self._text)
        else:
            span = self._text_width() + self._GAP_PX
            x = self._PAD_X - self._offset
            painter.drawText(x, baseline_y, self._text)
            painter.drawText(x + span, baseline_y, self._text)
        painter.end()


class RemoteWindow(QWidget):
    """Always-on-top compact floating remote control window."""

    def __init__(
        self,
        worker: CommandQueueWorker,
        presets: RemotePresets,
        icon: QIcon,
        media_monitor: MediaMonitorWorker | None = None,
    ) -> None:
        super().__init__()
        self._worker = worker
        self._media_monitor = media_monitor
        self._presets = presets
        self._devices: list[DeviceInfo] = []
        self._connect_worker_thread: WirelessConnectWorker | None = None

        self.setObjectName("RemoteWindow")
        self.setWindowTitle("Phone Remote")
        self.setWindowIcon(icon)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setFixedWidth(268)
        self.setStyleSheet(WIDGET_STYLESHEET)

        self._build_ui()
        self._connect_worker()

        if presets.warning:
            self.set_status(presets.warning, error=False)

    def _make_btn(
        self,
        text: str,
        action: RemoteAction,
        object_name: str | None = None,
        tooltip: str = "",
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        btn.setFixedHeight(32)
        if object_name:
            btn.setObjectName(object_name)
        if tooltip:
            btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _checked=False, a=action: self.dispatch(a))
        return btn

    @staticmethod
    def _equal_row(buttons: list[QPushButton]) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(4)
        for btn in buttons:
            row.addWidget(btn, 1)
        return row

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        # Top device bar
        top_row = QHBoxLayout()
        top_row.setSpacing(4)
        self._device_combo = QComboBox()
        self._device_combo.setMinimumWidth(155)
        self._device_combo.currentIndexChanged.connect(self._on_device_selection_changed)
        top_row.addWidget(self._device_combo, 1)

        refresh_btn = QPushButton("↻")
        refresh_btn.setObjectName("SmallIconBtn")
        refresh_btn.setToolTip("기기 목록 새로고침")
        refresh_btn.clicked.connect(self.refresh_devices)
        top_row.addWidget(refresh_btn)

        hide_btn = QPushButton("—")
        hide_btn.setObjectName("SmallIconBtn")
        hide_btn.setToolTip("트레이로 숨기기")
        hide_btn.clicked.connect(self.hide)
        top_row.addWidget(hide_btn)
        root.addLayout(top_row)

        # Wireless ADB auto-connect bar
        adb_row = QHBoxLayout()
        adb_row.setSpacing(4)
        self._ip_input = QLineEdit()
        self._ip_input.setPlaceholderText("폰 IP (예: 172.30.1.98)")
        saved_ip = load_last_ip()
        if saved_ip:
            self._ip_input.setText(saved_ip)
        self._ip_input.returnPressed.connect(self.connect_wireless)
        adb_row.addWidget(self._ip_input, 1)

        self._connect_btn = QPushButton("무선 연결")
        self._connect_btn.setObjectName("SmallIconBtn")
        self._connect_btn.setToolTip("입력한 IP의 무선 디버깅 포트(30000~49999)를 찾아 ADB 연결")
        self._connect_btn.clicked.connect(self.connect_wireless)
        adb_row.addWidget(self._connect_btn)
        root.addLayout(adb_row)

        # Wireless ADB pairing bar (6-digit code only; port is discovered automatically)
        pair_row = QHBoxLayout()
        pair_row.setSpacing(4)
        self._pair_code_input = QLineEdit()
        self._pair_code_input.setPlaceholderText("페어링 코드 6자리 (포트 자동 탐색)")
        self._pair_code_input.setMaxLength(8)
        self._pair_code_input.returnPressed.connect(self.pair_wireless)
        pair_row.addWidget(self._pair_code_input, 1)

        self._pair_btn = QPushButton("페어링")
        self._pair_btn.setObjectName("SmallIconBtn")
        self._pair_btn.setToolTip("폰에 뜬 6자리 페어링 코드만 입력하면 포트를 찾아 페어링 후 자동 연결")
        self._pair_btn.clicked.connect(self.pair_wireless)
        pair_row.addWidget(self._pair_btn)
        root.addLayout(pair_row)

        # Now-playing marquee title bar
        self._now_playing = MarqueeLabel()
        root.addWidget(self._now_playing)

        # Media & volume section
        media_title = QLabel("미디어 / 볼륨")
        media_title.setObjectName("SectionTitle")
        root.addWidget(media_title)

        media_row = self._equal_row(
            [
                self._make_btn("⏮", RemoteAction("hardware", "이전", ("media-previous",)), tooltip="이전 트랙"),
                self._make_btn(
                    "⏯",
                    RemoteAction("hardware", "재생/일시정지", ("media-play-pause",)),
                    object_name="PrimaryBtn",
                    tooltip="재생 / 일시정지",
                ),
                self._make_btn("⏭", RemoteAction("hardware", "다음", ("media-next",)), tooltip="다음 트랙"),
            ]
        )
        root.addLayout(media_row)

        seek_row = self._equal_row(
            [
                self._make_btn(
                    "⏪ -10s",
                    RemoteAction("seek", "10초 뒤로", ("back",)),
                    tooltip="플레이어 왼쪽 더블탭 (가로/세로 자동 대응)",
                ),
                self._make_btn(
                    "⏩ +10s",
                    RemoteAction("seek", "10초 앞으로", ("forward",)),
                    tooltip="플레이어 오른쪽 더블탭 (가로/세로 자동 대응)",
                ),
            ]
        )
        root.addLayout(seek_row)

        self._vol_buttons = [
            self._make_btn("🔉 -", RemoteAction("hardware", "볼륨-", ("volume-down",)), tooltip="볼륨 줄이기"),
            self._make_btn("🔇", RemoteAction("hardware", "음소거", ("mute",)), tooltip="음소거 토글"),
            self._make_btn("🔊 +", RemoteAction("hardware", "볼륨+", ("volume-up",)), tooltip="볼륨 키우기"),
        ]
        root.addLayout(self._equal_row(self._vol_buttons))

        # Swipe D-pad
        swipe_title = QLabel("스와이프 / 터치")
        swipe_title.setObjectName("SectionTitle")
        root.addWidget(swipe_title)

        dpad = QGridLayout()
        dpad.setSpacing(4)
        for col in range(3):
            dpad.setColumnStretch(col, 1)
        swipes = self._presets.swipes
        cx, cy = self._presets.tap_center
        dpad.addWidget(
            self._make_btn("▲ 위", self._swipe_action("위로 스와이프", swipes["up"])), 0, 1
        )
        dpad.addWidget(
            self._make_btn("◀ 좌", self._swipe_action("왼쪽 스와이프", swipes["left"])), 1, 0
        )
        dpad.addWidget(
            self._make_btn(
                "● 탭",
                RemoteAction("tap", "화면 탭", (str(cx), str(cy))),
                object_name="PrimaryBtn",
                tooltip="화면 중앙 탭 (쇼츠 재생/정지)",
            ),
            1,
            1,
        )
        dpad.addWidget(
            self._make_btn("▶ 우", self._swipe_action("오른쪽 스와이프", swipes["right"])), 1, 2
        )
        dpad.addWidget(
            self._make_btn("▼ 아래", self._swipe_action("아래로 스와이프", swipes["down"])), 2, 1
        )
        root.addLayout(dpad)

        # System navigation
        nav_row = self._equal_row(
            [
                self._make_btn("◁ 뒤로", RemoteAction("nav", "뒤로가기", ("back",))),
                self._make_btn("○ 홈", RemoteAction("nav", "홈", ("home",))),
                self._make_btn("▢ 최근", RemoteAction("nav", "최근 앱", ("app-switcher",))),
            ]
        )
        root.addLayout(nav_row)

        # Quick launch apps
        apps_title = QLabel("빠른 앱 실행")
        apps_title.setObjectName("SectionTitle")
        root.addWidget(apps_title)

        app_grid = QGridLayout()
        app_grid.setSpacing(4)
        for col in range(3):
            app_grid.setColumnStretch(col, 1)
        for idx, app_preset in enumerate(self._presets.apps):
            btn = self._make_btn(
                app_preset.label,
                RemoteAction("open", f"실행: {app_preset.label}", (app_preset.package,)),
                tooltip=app_preset.package,
            )
            app_grid.addWidget(btn, idx // 3, idx % 3)
        root.addLayout(app_grid)

        # Status bar
        self._status_label = QLabel("기기 조회 중...")
        self._status_label.setObjectName("StatusBar")
        root.addWidget(self._status_label)

    @staticmethod
    def _swipe_action(label: str, coords: tuple[int, int, int, int]) -> RemoteAction:
        return RemoteAction(
            kind="swipe",
            label=label,
            args=tuple(str(v) for v in coords),
        )

    def _connect_worker(self) -> None:
        self._worker.devices_loaded.connect(self._on_devices_loaded)
        self._worker.command_started.connect(lambda lbl: self.set_status(f"실행 중: {lbl}..."))
        self._worker.command_finished.connect(self._on_command_finished)
        self._worker.action_succeeded.connect(self._on_action_succeeded)
        if self._media_monitor is not None:
            self._media_monitor.media_updated.connect(self._on_media_updated)

    def _on_command_finished(self, ok: bool, msg: str) -> None:
        self.set_status(msg, error=not ok)

    def _on_action_succeeded(self, _kind: str) -> None:
        if self._media_monitor is not None:
            QTimer.singleShot(450, self._media_monitor.trigger_refresh)

    def _on_device_selection_changed(self, _index: int) -> None:
        if self._media_monitor is not None:
            self._media_monitor.set_device(self.selected_device())

    def _on_media_updated(self, track: MediaTrack | None) -> None:
        if track is None:
            self._now_playing.set_track("재생 중인 미디어 없음", active=False)
            return
        self._now_playing.set_track(track.display_text, active=(track.state == "PLAYING"))

    def refresh_devices(self) -> None:
        """Trigger asynchronous device list refresh."""
        self.set_status("기기 목록 새로고침 중...")
        self._worker.enqueue_refresh()

    def connect_wireless(self) -> None:
        """Scan wireless debugging ports for entered IP and run `adb connect` asynchronously."""
        self._start_wireless_task(pairing_code="")

    def pair_wireless(self) -> None:
        """Discover pairing port, pair using 6-digit code, and connect automatically."""
        code_text = self._pair_code_input.text().strip()
        if not code_text:
            self.set_status("폰에 뜬 6자리 페어링 코드를 입력해", error=True)
            self._pair_code_input.setFocus()
            return
        self._start_wireless_task(pairing_code=code_text)

    def _start_wireless_task(self, *, pairing_code: str) -> None:
        if self._connect_worker_thread is not None and self._connect_worker_thread.isRunning():
            return
        ip_text = self._ip_input.text().strip()
        if not ip_text:
            self.set_status("연결할 폰 IP를 입력해", error=True)
            self._ip_input.setFocus()
            return

        self._connect_btn.setEnabled(False)
        self._pair_btn.setEnabled(False)
        if pairing_code:
            self._pair_btn.setText("페어링 중...")
            self.set_status(f"{ip_text} 페어링 포트 탐색 중...")
        else:
            self._connect_btn.setText("연결 중...")
            self.set_status(f"{ip_text} 무선 디버깅 포트 스캔 중...")

        thread = WirelessConnectWorker(ip_text, pairing_code=pairing_code)
        thread.finished_with_result.connect(
            lambda ok, msg, norm, paired=bool(pairing_code): self._on_wireless_connect_finished(
                ok, msg, norm, clear_pair=paired
            )
        )
        self._connect_worker_thread = thread
        thread.start()

    def _on_wireless_connect_finished(
        self, ok: bool, message: str, normalized_ip: str, *, clear_pair: bool = False
    ) -> None:
        self._connect_btn.setEnabled(True)
        self._connect_btn.setText("무선 연결")
        self._pair_btn.setEnabled(True)
        self._pair_btn.setText("페어링")
        if ok:
            if clear_pair:
                self._pair_code_input.clear()
            if normalized_ip:
                self._ip_input.setText(normalized_ip)
                save_last_ip(normalized_ip)
            self.set_status(message, error=False)
            self._worker.enqueue_refresh()
        else:
            self.set_status(message, error=True)

    def _on_devices_loaded(self, devices: list[DeviceInfo], error: str) -> None:
        prev_id = self.selected_device().id if self.selected_device() else None
        self._devices = list(devices)
        self._device_combo.clear()

        if error:
            self.set_status(error, error=True)
            return

        if not self._devices:
            self.set_status("연결된 기기 없음", error=True)
            return

        selected_idx = 0
        for idx, dev in enumerate(self._devices):
            self._device_combo.addItem(dev.display_label, dev)
            if prev_id and dev.id == prev_id:
                selected_idx = idx
            elif not prev_id and dev.booted and selected_idx == 0 and not self._devices[0].booted:
                selected_idx = idx

        self._device_combo.setCurrentIndex(selected_idx)
        current = self.selected_device()
        if current and not self._ip_input.text().strip():
            detected_ip = extract_ip_from_serial(current.id)
            if detected_ip:
                self._ip_input.setText(detected_ip)
                save_last_ip(detected_ip)
        if self._media_monitor is not None:
            self._media_monitor.set_device(current)
        if current and current.booted:
            self.set_status(f"연결됨: {current.name} ({current.id})")
        else:
            self.set_status("부팅된 기기를 선택하거나 USB/무선 ADB를 확인해", error=True)

    def selected_device(self) -> DeviceInfo | None:
        """Return currently selected device in the combo box."""
        idx = self._device_combo.currentIndex()
        if idx < 0:
            return None
        dev = self._device_combo.itemData(idx)
        return dev if isinstance(dev, DeviceInfo) else None

    def dispatch(self, action: RemoteAction) -> None:
        """Queue a remote action for the currently selected booted device."""
        device = self.selected_device()
        if not device:
            self.set_status("선택된 기기 없음 — 새로고침 눌러봐", error=True)
            return
        if not device.booted:
            self.set_status(f"{device.name} 꺼져 있음 — 부팅된 기기 선택해", error=True)
            return
        self._worker.enqueue_action(action, device)

    def set_status(self, message: str, error: bool = False) -> None:
        """Update bottom status bar text and color."""
        color = "#ff7b72" if error else "#9ecbff"
        self._status_label.setStyleSheet(
            f"color: {color}; background-color: #111318; border-radius: 5px; padding: 4px 6px; font-size: 11px;"
        )
        self._status_label.setText(message)

    def show_and_raise(self) -> None:
        """Show the widget from tray or background and bring it to the front."""
        self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    def toggle_visibility(self) -> None:
        """Toggle widget visibility and bring it forward when shown."""
        if self.isVisible():
            self.hide()
        else:
            self.show_and_raise()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt override
        """Resume background media metadata polling when widget becomes visible."""
        super().showEvent(event)
        if self._media_monitor is not None:
            self._media_monitor.set_polling_enabled(True)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt override
        """Pause background media metadata polling while hidden in tray."""
        super().hideEvent(event)
        if self._media_monitor is not None:
            self._media_monitor.set_polling_enabled(False)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        """Hide to tray instead of quitting when user clicks the window close button."""
        event.ignore()
        self.hide()

    def shutdown(self) -> None:
        """Wait briefly for any active wireless connect worker before exiting."""
        if self._connect_worker_thread is not None and self._connect_worker_thread.isRunning():
            self._connect_worker_thread.wait(2000)


class RemoteTray(QSystemTrayIcon):
    """System tray icon and quick-action menu for the phone remote."""

    def __init__(
        self,
        window: RemoteWindow,
        icon: QIcon,
        on_quit: Callable[[], None],
    ) -> None:
        super().__init__(icon, window)
        self._window = window
        self.setToolTip("Phone Remote (adb)")
        self.activated.connect(self._on_activated)

        self._menu = QMenu(window)
        menu = self._menu
        toggle_action = QAction("위젯 보이기 / 숨기기", menu)
        toggle_action.triggered.connect(self._window.toggle_visibility)
        menu.addAction(toggle_action)
        menu.addSeparator()

        quick_items = [
            ("재생 / 일시정지", RemoteAction("hardware", "재생/일시정지", ("media-play-pause",))),
            ("다음 트랙", RemoteAction("hardware", "다음", ("media-next",))),
            ("볼륨 +", RemoteAction("hardware", "볼륨+", ("volume-up",))),
            ("볼륨 -", RemoteAction("hardware", "볼륨-", ("volume-down",))),
            ("홈 화면", RemoteAction("nav", "홈", ("home",))),
        ]
        for label, remote_action in quick_items:
            act = QAction(label, menu)
            act.triggered.connect(lambda _checked=False, a=remote_action: self._window.dispatch(a))
            menu.addAction(act)

        menu.addSeparator()
        refresh_action = QAction("기기 새로고침", menu)
        refresh_action.triggered.connect(self._window.refresh_devices)
        menu.addAction(refresh_action)

        quit_action = QAction("종료", menu)
        quit_action.triggered.connect(on_quit)
        menu.addAction(quit_action)

        self.setContextMenu(menu)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._window.toggle_visibility()
