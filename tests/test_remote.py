"""Unit tests for pure-adb commands, wireless discovery, media monitor, presets, and UI."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from adb_connector import (
    connect_wireless_adb,
    extract_ip_from_serial,
    find_connected_serial,
    find_stale_serials,
    load_last_ip,
    pair_and_connect_wireless_adb,
    parse_mdns_ports,
    parse_nmap_open_ports,
    save_last_ip,
    validate_ip,
    validate_pairing_code,
)
from device_worker import (
    DeviceInfo,
    RemoteAction,
    build_command,
    build_double_tap_command,
    parse_adb_devices,
    parse_display_bounds,
    resolve_seek_point,
    subprocess_creation_flags,
)
from media_monitor import MediaMonitorWorker, parse_media_sessions
from presets import (
    DEFAULT_APPS,
    DEFAULT_SWIPES,
    DEFAULT_TAP_CENTER,
    load_presets,
    resolve_presets_path,
)
from ui_widget import should_scroll_text


SAMPLE_ADB_DEVICES = """List of devices attached
100.114.163.93:39745   offline product:dm2qksx model:SM_S916N device:dm2q transport_id:16
100.114.163.93:44875   device product:dm2qksx model:SM_S916N device:dm2q transport_id:17
emulator-5554          offline transport_id:2
"""


class DeviceWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.android_dev = DeviceInfo(
            id="100.114.163.93:44875",
            name="SM S916N",
            platform="android",
            kind="device",
            booted=True,
        )

    def test_parse_adb_devices_sorts_online_first(self) -> None:
        devices = parse_adb_devices(SAMPLE_ADB_DEVICES)
        self.assertEqual(len(devices), 3)
        self.assertEqual(devices[0].id, "100.114.163.93:44875")
        self.assertTrue(devices[0].booted)
        self.assertEqual(devices[0].name, "SM S916N")
        self.assertFalse(devices[1].booted)
        self.assertEqual(devices[2].kind, "emulator")

    def test_build_hardware_and_nav_keyevent_commands(self) -> None:
        play = build_command(
            "/usr/bin/adb",
            RemoteAction("hardware", "재생", ("media-play-pause",)),
            self.android_dev,
        )
        self.assertEqual(
            play,
            ["/usr/bin/adb", "-s", "100.114.163.93:44875", "shell", "input", "keyevent", "85"],
        )

        home = build_command(
            "adb",
            RemoteAction("nav", "홈", ("home",)),
            self.android_dev,
        )
        self.assertEqual(
            home,
            ["adb", "-s", "100.114.163.93:44875", "shell", "input", "keyevent", "3"],
        )

    def test_build_swipe_tap_and_open_commands(self) -> None:
        swipe = build_command(
            "adb",
            RemoteAction("swipe", "위", ("540", "1500", "540", "700")),
            self.android_dev,
        )
        self.assertEqual(
            swipe,
            [
                "adb",
                "-s",
                "100.114.163.93:44875",
                "shell",
                "input",
                "swipe",
                "540",
                "1500",
                "540",
                "700",
                "280",
            ],
        )

        tap = build_command(
            "adb",
            RemoteAction("tap", "탭", ("540", "1109")),
            self.android_dev,
        )
        self.assertEqual(
            tap,
            ["adb", "-s", "100.114.163.93:44875", "shell", "input", "tap", "540", "1109"],
        )

        open_cmd = build_command(
            "adb",
            RemoteAction("open", "YouTube", ("app.morphe.android.youtube",)),
            self.android_dev,
        )
        self.assertEqual(
            open_cmd,
            [
                "adb",
                "-s",
                "100.114.163.93:44875",
                "shell",
                "monkey",
                "-p",
                "app.morphe.android.youtube",
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ],
        )

    def test_windows_creation_flags(self) -> None:
        self.assertEqual(subprocess_creation_flags(platform="linux"), 0)
        self.assertNotEqual(subprocess_creation_flags(platform="win32"), 0)

    def test_parse_display_bounds_and_resolve_seek_point(self) -> None:
        portrait_dump = "init=1080x2340 cur=1080x2340 app=1080x2340"
        pw, ph = parse_display_bounds(portrait_dump)
        self.assertEqual((pw, ph), (1080, 2340))
        self.assertEqual(resolve_seek_point(pw, ph, "back"), (270, 397))
        self.assertEqual(resolve_seek_point(pw, ph, "forward"), (810, 397))

        landscape_dump = "init=1080x2340 cur=2340x1080 app=2340x1080"
        lw, lh = parse_display_bounds(landscape_dump)
        self.assertEqual((lw, lh), (2340, 1080))
        self.assertEqual(resolve_seek_point(lw, lh, "back"), (585, 540))
        self.assertEqual(resolve_seek_point(lw, lh, "forward"), (1755, 540))

        self.assertEqual(
            build_double_tap_command("adb", 810, 397, self.android_dev),
            [
                "adb",
                "-s",
                "100.114.163.93:44875",
                "shell",
                "input tap 810 397 && input tap 810 397",
            ],
        )


class PresetTests(unittest.TestCase):
    def test_load_project_presets(self) -> None:
        presets = load_presets(Path(__file__).resolve().parent.parent / "presets.json")
        self.assertIsNone(presets.warning)
        self.assertEqual(presets.apps[0].package, "app.morphe.android.youtube")
        self.assertEqual(presets.tap_center, (540, 1109))

    def test_missing_file_falls_back_to_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            presets = load_presets(Path(tmp) / "missing.json")
        self.assertIsNotNone(presets.warning)
        self.assertEqual(presets.apps, DEFAULT_APPS)
        self.assertEqual(presets.swipes, DEFAULT_SWIPES)

    def test_corrupted_json_falls_back_to_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "presets.json"
            bad.write_text("{not valid json", encoding="utf-8")
            presets = load_presets(bad)
        self.assertIsNotNone(presets.warning)
        self.assertEqual(presets.tap_center, DEFAULT_TAP_CENTER)

    def test_frozen_prefers_external_presets_next_to_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist_dir = Path(tmp)
            exe = dist_dir / "phone-remote.exe"
            exe.write_text("", encoding="utf-8")
            external = dist_dir / "presets.json"
            external.write_text("{}", encoding="utf-8")

            resolved = resolve_presets_path(None, frozen=True, executable=str(exe))
            self.assertEqual(resolved.resolve(), external.resolve())


SAMPLE_DUMPSYS = """
    package=com.android.server.telecom
    state=null
    metadata: null
  Sessions Stack - have 2 sessions:
    YouTube playerlib app.morphe.android.apps.youtube.music/YouTube playerlib/54 (userId=0)
      package=app.morphe.android.apps.youtube.music
      state=PlaybackState {state=PLAYING(3), position=0}
      metadata: size=9, description=ONE MORE TIME, ALLDAY PROJECT, ONE MORE TIME
    YouTube playerlib app.morphe.android.youtube/YouTube playerlib/186 (userId=0)
      package=app.morphe.android.youtube
      state=PlaybackState {state=STOPPED(1), position=0}
      metadata: size=6, description=null, null, null
"""


class MediaMonitorTests(unittest.TestCase):
    def test_prefers_playing_session_over_stopped(self) -> None:
        track = parse_media_sessions(SAMPLE_DUMPSYS)
        self.assertIsNotNone(track)
        assert track is not None
        self.assertEqual(track.package, "app.morphe.android.apps.youtube.music")
        self.assertEqual(track.state, "PLAYING")
        self.assertEqual(track.title, "ONE MORE TIME")
        self.assertEqual(track.artist, "ALLDAY PROJECT")
        self.assertEqual(track.display_text, "▶ ONE MORE TIME — ALLDAY PROJECT")

    def test_returns_paused_when_nothing_playing(self) -> None:
        paused_dump = SAMPLE_DUMPSYS.replace("state=PLAYING(3)", "state=PAUSED(2)")
        track = parse_media_sessions(paused_dump)
        self.assertIsNotNone(track)
        assert track is not None
        self.assertEqual(track.state, "PAUSED")
        self.assertTrue(track.display_text.startswith("⏸ "))

    def test_returns_none_when_no_metadata(self) -> None:
        empty_dump = """
  Sessions Stack - have 1 sessions:
    YouTube playerlib app.morphe.android.youtube/1 (userId=0)
      package=app.morphe.android.youtube
      state=PlaybackState {state=STOPPED(1), position=0}
      metadata: size=6, description=null, null, null
"""
        self.assertIsNone(parse_media_sessions(empty_dump))

    def test_marquee_scroll_threshold(self) -> None:
        self.assertFalse(should_scroll_text(180, 232))
        self.assertFalse(should_scroll_text(232, 232))
        self.assertTrue(should_scroll_text(233, 232))
        self.assertFalse(should_scroll_text(100, 0))

    def test_volume_buttons_have_uniform_size(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from device_worker import CommandQueueWorker
        from ui_widget import RemoteWindow, create_remote_icon

        app = QApplication.instance() or QApplication([])
        worker = CommandQueueWorker()
        win = RemoteWindow(worker=worker, presets=load_presets(), icon=create_remote_icon())
        win.layout().activate()
        sizes = [(b.width(), b.height()) for b in win._vol_buttons]
        self.assertEqual(len(set(sizes)), 1, f"Volume buttons differ in size: {sizes}")
        app.processEvents()

    def test_media_monitor_only_calls_dumpsys_media_session(self) -> None:
        dev = DeviceInfo(
            id="100.114.163.93:44875",
            name="SM S916N",
            platform="android",
            kind="device",
            booted=True,
        )
        worker = MediaMonitorWorker()
        with (
            patch("media_monitor.resolve_adb_bin", return_value="/usr/bin/adb"),
            patch(
                "media_monitor.subprocess.run",
                return_value=subprocess.CompletedProcess(["adb"], 0, stdout=SAMPLE_DUMPSYS, stderr=""),
            ) as mock_run,
        ):
            track = worker._poll_device(dev)

        self.assertIsNotNone(track)
        assert track is not None
        self.assertEqual(track.title, "ONE MORE TIME")
        mock_run.assert_called_once()
        self.assertEqual(
            mock_run.call_args.args[0],
            ["/usr/bin/adb", "-s", "100.114.163.93:44875", "shell", "dumpsys", "media_session"],
        )


class SingleInstanceTests(unittest.TestCase):
    def test_second_instance_notifies_first_and_exits(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from single_instance import SingleInstanceGuard

        app = QApplication.instance() or QApplication([])
        name = f"phone-remote-test-{os.getpid()}-{time.monotonic_ns()}"

        primary = SingleInstanceGuard(server_name=name)
        self.assertFalse(primary.try_notify_running(timeout_ms=100))
        self.assertTrue(primary.start_server())

        activated: list[bool] = []
        primary.activate_requested.connect(lambda: activated.append(True))

        secondary = SingleInstanceGuard(server_name=name)
        self.assertTrue(secondary.try_notify_running(timeout_ms=300))

        deadline = time.monotonic() + 1.0
        while not activated and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

        primary.close()
        self.assertEqual(activated, [True])


class WirelessAdbConnectorTests(unittest.TestCase):
    def test_validate_and_extract_ip(self) -> None:
        self.assertEqual(validate_ip(" 172.30.1.98 "), "172.30.1.98")
        self.assertIsNone(validate_ip("not-an-ip"))
        self.assertIsNone(validate_ip(""))
        self.assertEqual(extract_ip_from_serial("172.30.1.98:39229"), "172.30.1.98")
        self.assertIsNone(extract_ip_from_serial("Pixel_API_35"))

    def test_find_connected_and_stale_serials_and_parse_nmap(self) -> None:
        devices_out = (
            "List of devices attached\n"
            "172.30.1.98:34149\toffline\n"
            "172.30.1.98:39229\tdevice\n"
        )
        self.assertEqual(find_connected_serial(devices_out, "172.30.1.98"), "172.30.1.98:39229")
        self.assertEqual(find_stale_serials(devices_out, "172.30.1.98"), ["172.30.1.98:34149"])
        self.assertIsNone(find_connected_serial("172.30.1.98:34149\toffline\n", "172.30.1.98"))

        nmap_out = "39229/tcp open  unknown\n41234/tcp open  unknown\n"
        self.assertEqual(parse_nmap_open_ports(nmap_out), [39229, 41234])

    def test_save_and_load_last_ip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            self.assertEqual(load_last_ip(state), "")
            save_last_ip("172.30.1.98", state)
            self.assertEqual(load_last_ip(state), "172.30.1.98")

    def test_connect_wireless_adb_returns_early_when_already_connected(self) -> None:
        with patch("adb_connector.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                ["adb", "devices"],
                0,
                stdout="List of devices attached\n172.30.1.98:39229\tdevice\n",
                stderr="",
            )
            ok, msg = connect_wireless_adb("172.30.1.98", adb_bin="/usr/bin/adb")
        self.assertTrue(ok)
        self.assertIn("172.30.1.98:39229", msg)
        mock_run.assert_called_once()

    def test_connect_wireless_adb_clears_stale_port_and_verifies_device(self) -> None:
        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if argv[1] == "devices" and len(calls) == 1:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="List of devices attached\n172.30.1.98:34149\toffline\n", stderr=""
                )
            if argv[1] == "disconnect":
                return subprocess.CompletedProcess(argv, 0, stdout="disconnected\n", stderr="")
            if argv[1] == "mdns":
                return subprocess.CompletedProcess(argv, 0, stdout="List of discovered mdns services\n", stderr="")
            if argv[1] == "connect":
                return subprocess.CompletedProcess(argv, 0, stdout="connected to 172.30.1.98:39229\n", stderr="")
            if argv[1] == "devices":
                return subprocess.CompletedProcess(
                    argv, 0, stdout="List of devices attached\n172.30.1.98:39229\tdevice\n", stderr=""
                )
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

        with (
            patch("adb_connector.subprocess.run", side_effect=fake_run),
            patch("adb_connector.scan_wireless_adb_ports", return_value=[39229]),
        ):
            ok, msg = connect_wireless_adb("172.30.1.98", adb_bin="/usr/bin/adb")

        self.assertTrue(ok)
        self.assertIn("172.30.1.98:39229", msg)
        self.assertEqual(calls[1], ["/usr/bin/adb", "disconnect", "172.30.1.98:34149"])
        self.assertEqual([c[1] for c in calls], ["devices", "disconnect", "mdns", "connect", "devices"])

    def test_connect_wireless_adb_disconnects_timed_out_port(self) -> None:
        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if argv[1] == "devices" and len(calls) == 1:
                return subprocess.CompletedProcess(argv, 0, stdout="List of devices attached\n", stderr="")
            if argv[1] == "mdns":
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if argv[1] == "connect" and argv[2].endswith(":39507"):
                raise subprocess.TimeoutExpired(argv, timeout=3.0)
            if argv[1] == "disconnect":
                return subprocess.CompletedProcess(argv, 0, stdout="disconnected\n", stderr="")
            if argv[1] == "connect" and argv[2].endswith(":43099"):
                return subprocess.CompletedProcess(argv, 0, stdout="connected to 172.30.1.98:43099\n", stderr="")
            if argv[1] == "devices":
                return subprocess.CompletedProcess(
                    argv, 0, stdout="List of devices attached\n172.30.1.98:43099\tdevice\n", stderr=""
                )
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

        with (
            patch("adb_connector.subprocess.run", side_effect=fake_run),
            patch("adb_connector.scan_wireless_adb_ports", return_value=[39507, 43099]),
        ):
            ok, msg = connect_wireless_adb("172.30.1.98", adb_bin="/usr/bin/adb")

        self.assertTrue(ok)
        self.assertIn("172.30.1.98:43099", msg)
        self.assertIn(["/usr/bin/adb", "disconnect", "172.30.1.98:39507"], calls)

    def test_validate_pairing_code_and_mdns_parser(self) -> None:
        self.assertEqual(validate_pairing_code(" 340-048 "), "340048")
        self.assertIsNone(validate_pairing_code("12345"))
        self.assertIsNone(validate_pairing_code("abcdef"))

        mdns = (
            "adb-R3CW-1\t_adb-tls-pairing._tcp\t100.114.163.93:45353\n"
            "adb-R3CW-2\t_adb-tls-connect._tcp\t100.114.163.93:42551\n"
        )
        self.assertEqual(parse_mdns_ports(mdns, "100.114.163.93", "_adb-tls-pairing._tcp"), [45353])
        self.assertEqual(parse_mdns_ports(mdns, "100.114.163.93", "_adb-tls-connect._tcp"), [42551])

    def test_pair_and_connect_wireless_adb_discovers_port_and_connects(self) -> None:
        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if argv[1] == "mdns":
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if argv[1] == "pair" and argv[2].endswith(":45353"):
                return subprocess.CompletedProcess(
                    argv, 0, stdout="Successfully paired to 100.114.163.93:45353\n", stderr=""
                )
            if argv[1] == "pair":
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="error: protocol fault")
            if argv[1] == "devices" and len([c for c in calls if c[1] == "devices"]) == 1:
                return subprocess.CompletedProcess(argv, 0, stdout="List of devices attached\n", stderr="")
            if argv[1] == "connect" and argv[2].endswith(":42551"):
                return subprocess.CompletedProcess(argv, 0, stdout="connected to 100.114.163.93:42551\n", stderr="")
            if argv[1] == "devices":
                return subprocess.CompletedProcess(
                    argv, 0, stdout="List of devices attached\n100.114.163.93:42551\tdevice\n", stderr=""
                )
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

        with (
            patch("adb_connector.subprocess.run", side_effect=fake_run),
            patch("adb_connector.scan_wireless_adb_ports", return_value=[39745, 45353, 42551]),
        ):
            ok, msg = pair_and_connect_wireless_adb("100.114.163.93", "340048", adb_bin="/usr/bin/adb")

        self.assertTrue(ok)
        self.assertIn("45353", msg)
        self.assertIn("42551", msg)
        # Ensure connect phase skipped pairing port 45353 and connected on 42551.
        connect_targets = [c[2] for c in calls if c[1] == "connect"]
        self.assertNotIn("100.114.163.93:45353", connect_targets)
        self.assertEqual(connect_targets[-1], "100.114.163.93:42551")


if __name__ == "__main__":
    unittest.main()
