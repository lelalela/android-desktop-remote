"""Entry point for the PyQt6 floating phone remote and tray app."""

from __future__ import annotations

import argparse
import sys

from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

from device_worker import CommandQueueWorker
from media_monitor import MediaMonitorWorker
from presets import load_presets
from single_instance import SingleInstanceGuard
from ui_widget import RemoteTray, RemoteWindow, create_remote_icon


def main(argv: list[str] | None = None) -> int:
    """Launch the tray and floating remote widget."""
    parser = argparse.ArgumentParser(description="Desktop floating phone remote")
    parser.add_argument(
        "--start-hidden",
        action="store_true",
        help="Start minimized to the system tray without showing the widget immediately",
    )
    args = parser.parse_args(argv)

    app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
    app.setApplicationName("Phone Remote")
    app.setQuitOnLastWindowClosed(False)

    guard = SingleInstanceGuard()
    if guard.try_notify_running():
        return 0
    guard.start_server()

    icon = create_remote_icon()
    presets = load_presets()
    worker = CommandQueueWorker(timeout_sec=10.0)
    worker.start()

    media_monitor = MediaMonitorWorker(interval_sec=2.5, timeout_sec=3.0)
    media_monitor.set_polling_enabled(not args.start_hidden)
    media_monitor.start()

    window = RemoteWindow(
        worker=worker,
        presets=presets,
        icon=icon,
        media_monitor=media_monitor,
    )
    tray = RemoteTray(window=window, icon=icon, on_quit=app.quit)

    if QSystemTrayIcon.isSystemTrayAvailable():
        tray.show()
    else:
        window.set_status("시스템 트레이 미지원 — 창 모드로 실행", error=False)

    guard.activate_requested.connect(window.show_and_raise)

    def shutdown_workers() -> None:
        guard.close()
        window.shutdown()
        media_monitor.stop()
        worker.stop()

    app.aboutToQuit.connect(shutdown_workers)

    if not args.start_hidden:
        window.show()

    window.refresh_devices()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
