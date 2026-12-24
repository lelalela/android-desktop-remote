"""Unit tests for device parsing, command builders, and preset loading."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adb_connector import (
    connect_wireless_adb,
    extract_ip_from_serial,
    find_connected_serial,
    load_last_ip,
    parse_nmap_open_ports,
    save_last_ip,
    validate_ip,
)
from device_worker import (
    DeviceInfo,
    RemoteAction,
    _subprocess_env,
    build_command,
    build_double_tap_command,
    build_ensure_session_command,
    is_session_bound_mismatch,
    is_session_not_found,
    parse_devices_json,
    prepare_subprocess_argv,
    resolve_seek_point_from_snapshot,
    run_agent_command,
    session_name_for_device,
    subprocess_creation_flags,
)
from media_monitor import (
    is_youtube_media_button_active,
    parse_media_sessions,
    parse_youtube_snapshot_json,
)
from presets import (
    DEFAULT_APPS,
    DEFAULT_SWIPES,
    DEFAULT_TAP_CENTER,
    load_presets,
    resolve_presets_path,
)
from ui_widget import should_scroll_text


SAMPLE_DEVICES_JSON = json.dumps(
    {
        "success": True,
        "data": {
            "devices": [
                {
                    "platform": "android",
                    "id": "Pixel_API_35",
                    "name": "Pixel_API_35",
                    "kind": "emulator",
                    "booted": False,
                },
                {
                    "platform": "android",
                    "id": "172.30.1.98:34215",
                    "name": "SM S916N",
                    "kind": "device",
                    "model": "SM-S916N",
                    "osVersion": "16",
                    "booted": True,
                },
            ]
        },
    }
)


class DeviceWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.android_dev = DeviceInfo(
            id="172.30.1.98:34215",
            name="SM S916N",
            platform="android",
            kind="device",
            booted=True,
        )
        self.ios_dev = DeviceInfo(
            id="00008110-00123456",
            name="iPhone",
            platform="ios",
            kind="device",
            booted=True,
        )

    def test_parse_devices_sorts_booted_device_first(self) -> None:
        devices = parse_devices_json(SAMPLE_DEVICES_JSON)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].id, "172.30.1.98:34215")
        self.assertTrue(devices[0].booted)
        self.assertFalse(devices[1].booted)

    def test_parse_devices_rejects_unsuccessful_payload(self) -> None:
        with self.assertRaises(ValueError):
            parse_devices_json('{"success": false}')

    def test_build_hardware_command(self) -> None:
        cmd = build_command(
            "/usr/bin/agent-device",
            RemoteAction("hardware", "재생", ("media-play-pause",)),
            self.android_dev,
        )
        self.assertEqual(
            cmd,
            [
                "/usr/bin/agent-device",
                "hardware-button",
                "media-play-pause",
                "--platform",
                "android",
                "--serial",
                "172.30.1.98:34215",
                "--session",
                "remote-172-30-1-98-34215",
            ],
        )

    def test_build_nav_and_open_commands(self) -> None:
        nav = build_command(
            "agent-device",
            RemoteAction("nav", "홈", ("home",)),
            self.android_dev,
        )
        self.assertEqual(
            nav,
            [
                "agent-device",
                "home",
                "--platform",
                "android",
                "--serial",
                "172.30.1.98:34215",
                "--session",
                "remote-172-30-1-98-34215",
            ],
        )

        open_cmd = build_command(
            "agent-device",
            RemoteAction("open", "YouTube", ("app.morphe.android.youtube",)),
            self.ios_dev,
        )
        self.assertEqual(
            open_cmd,
            [
                "agent-device",
                "open",
                "app.morphe.android.youtube",
                "--platform",
                "ios",
                "--udid",
                "00008110-00123456",
                "--session",
                "remote-00008110-00123456",
            ],
        )

    def test_build_swipe_and_tap_commands(self) -> None:
        swipe = build_command(
            "agent-device",
            RemoteAction("swipe", "위", ("540", "1600", "540", "500")),
            self.android_dev,
        )
        self.assertEqual(
            swipe,
            [
                "agent-device",
                "swipe",
                "540",
                "1600",
                "540",
                "500",
                "--no-post-gesture-stabilization",
                "--platform",
                "android",
                "--serial",
                "172.30.1.98:34215",
                "--session",
                "remote-172-30-1-98-34215",
            ],
        )

        tap = build_command(
            "agent-device",
            RemoteAction("tap", "탭", ("540", "1109")),
            self.android_dev,
        )
        self.assertEqual(
            tap,
            [
                "agent-device",
                "press",
                "540",
                "1109",
                "--platform",
                "android",
                "--serial",
                "172.30.1.98:34215",
                "--session",
                "remote-172-30-1-98-34215",
            ],
        )

    def test_subprocess_env_preserves_symlink_bin_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "nvm" / "bin"
            target_dir = root / "lib" / "pkg"
            bin_dir.mkdir(parents=True)
            target_dir.mkdir(parents=True)
            real_bin = target_dir / "cli.js"
            real_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            link_bin = bin_dir / "agent-device"
            link_bin.symlink_to(real_bin)

            env = _subprocess_env(str(link_bin))
            self.assertEqual(env["PATH"].split(os.pathsep)[0], str(bin_dir))

    def test_windows_cmd_wrapping_and_creation_flags(self) -> None:
        cmd = [r"C:\Users\me\AppData\Roaming\npm\agent-device.cmd", "home", "--platform", "android"]
        wrapped = prepare_subprocess_argv(cmd, platform="win32")
        self.assertEqual(wrapped[1:], ["/c", *cmd])
        self.assertEqual(prepare_subprocess_argv(cmd, platform="linux"), cmd)

        self.assertEqual(subprocess_creation_flags(platform="linux"), 0)
        self.assertNotEqual(subprocess_creation_flags(platform="win32"), 0)

    def test_session_not_found_triggers_open_and_retry(self) -> None:
        self.assertTrue(is_session_not_found("Error: No active session.\nCode: SESSION_NOT_FOUND", ""))
        self.assertFalse(is_session_not_found("Error: Device offline", ""))
        self.assertEqual(session_name_for_device(self.android_dev), "remote-172-30-1-98-34215")
        self.assertEqual(
            build_ensure_session_command("agent-device", self.android_dev),
            [
                "agent-device",
                "open",
                "--platform",
                "android",
                "--serial",
                "172.30.1.98:34215",
                "--session",
                "remote-172-30-1-98-34215",
            ],
        )

        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if len(calls) == 1:
                return subprocess.CompletedProcess(
                    argv, 1, stdout="", stderr="Error: No active session.\nCode: SESSION_NOT_FOUND"
                )
            if len(calls) == 2:
                return subprocess.CompletedProcess(argv, 0, stdout="Opened: remote\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="OK\n", stderr="")

        with patch("device_worker.subprocess.run", side_effect=fake_run):
            res = run_agent_command(
                "agent-device",
                [
                    "agent-device",
                    "home",
                    "--platform",
                    "android",
                    "--serial",
                    "172.30.1.98:34215",
                    "--session",
                    "remote-172-30-1-98-34215",
                ],
                self.android_dev,
                timeout_sec=5.0,
            )

        self.assertEqual(res.returncode, 0)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][:2], ["agent-device", "open"])
        self.assertEqual(calls[2][:2], ["agent-device", "home"])

    def test_session_bound_mismatch_closes_and_reopens(self) -> None:
        self.assertTrue(
            is_session_bound_mismatch(
                'Session "remote-x" is already bound to android device (1.2.3.4:1111).', ""
            )
        )
        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if len(calls) == 1:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout="",
                    stderr='Error: Session "remote-x" is already bound to android device.',
                )
            return subprocess.CompletedProcess(argv, 0, stdout="OK\n", stderr="")

        with patch("device_worker.subprocess.run", side_effect=fake_run):
            res = run_agent_command(
                "agent-device",
                ["agent-device", "hardware-button", "volume-up"],
                self.android_dev,
                timeout_sec=5.0,
            )

        self.assertEqual(res.returncode, 0)
        self.assertEqual([c[1] for c in calls], ["hardware-button", "close", "open", "hardware-button"])

    def test_resolve_seek_point_portrait_and_landscape(self) -> None:
        portrait_snap = json.dumps(
            {
                "success": True,
                "data": {
                    "viewport": {"width": 1080, "height": 2340},
                    "nodes": [
                        {
                            "identifier": "app.morphe.android.youtube:id/watch_player",
                            "label": "동영상 플레이어",
                            "rect": {"x": 0, "y": 94, "width": 1080, "height": 608},
                        }
                    ],
                },
            }
        )
        self.assertEqual(resolve_seek_point_from_snapshot(portrait_snap, "back"), (270, 398))
        self.assertEqual(resolve_seek_point_from_snapshot(portrait_snap, "forward"), (810, 398))

        landscape_snap = json.dumps(
            {
                "success": True,
                "data": {
                    "viewport": {"width": 2340, "height": 1080},
                    "nodes": [
                        {
                            "identifier": "app.morphe.android.youtube:id/watch_player",
                            "rect": {"x": 0, "y": 0, "width": 2340, "height": 1080},
                        }
                    ],
                },
            }
        )
        self.assertEqual(resolve_seek_point_from_snapshot(landscape_snap, "back"), (585, 540))
        self.assertEqual(resolve_seek_point_from_snapshot(landscape_snap, "forward"), (1755, 540))

    def test_resolve_seek_point_falls_back_to_viewport_and_double_tap_cmd(self) -> None:
        viewport_only = json.dumps(
            {"success": True, "data": {"viewport": {"width": 2000, "height": 1000}, "nodes": []}}
        )
        self.assertEqual(resolve_seek_point_from_snapshot(viewport_only, "back"), (500, 500))
        self.assertEqual(resolve_seek_point_from_snapshot(viewport_only, "forward"), (1500, 500))

        self.assertEqual(
            build_double_tap_command("agent-device", 810, 398, self.android_dev),
            [
                "agent-device",
                "press",
                "810",
                "398",
                "--double-tap",
                "--platform",
                "android",
                "--serial",
                "172.30.1.98:34215",
                "--session",
                "remote-172-30-1-98-34215",
            ],
        )


class WirelessAdbConnectorTests(unittest.TestCase):
    def test_validate_and_extract_ip(self) -> None:
        self.assertEqual(validate_ip(" 172.30.1.98 "), "172.30.1.98")
        self.assertIsNone(validate_ip("not-an-ip"))
        self.assertIsNone(validate_ip(""))
        self.assertEqual(extract_ip_from_serial("172.30.1.98:39229"), "172.30.1.98")
        self.assertIsNone(extract_ip_from_serial("Pixel_API_35"))

    def test_find_connected_serial_and_parse_nmap(self) -> None:
        devices_out = (
            "List of devices attached\n"
            "172.30.1.98:34149\toffline\n"
            "172.30.1.98:39229\tdevice\n"
        )
        self.assertEqual(find_connected_serial(devices_out, "172.30.1.98"), "172.30.1.98:39229")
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
                ["adb", "devices"], 0, stdout="List of devices attached\n172.30.1.98:39229\tdevice\n", stderr=""
            )
            ok, msg = connect_wireless_adb("172.30.1.98", adb_bin="/usr/bin/adb")
        self.assertTrue(ok)
        self.assertIn("172.30.1.98:39229", msg)
        mock_run.assert_called_once()

    def test_connect_wireless_adb_scans_and_connects(self) -> None:
        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if argv[1] == "devices":
                return subprocess.CompletedProcess(argv, 0, stdout="List of devices attached\n", stderr="")
            if argv[1] == "disconnect":
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if argv[1] == "connect":
                return subprocess.CompletedProcess(argv, 0, stdout="connected to 172.30.1.98:39229\n", stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

        with (
            patch("adb_connector.subprocess.run", side_effect=fake_run),
            patch("adb_connector.scan_wireless_adb_ports", return_value=[39229]),
        ):
            ok, msg = connect_wireless_adb("172.30.1.98", adb_bin="/usr/bin/adb")

        self.assertTrue(ok)
        self.assertIn("172.30.1.98:39229", msg)
        self.assertEqual([c[1] for c in calls], ["devices", "disconnect", "connect"])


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

    def test_youtube_media_button_detection(self) -> None:
        dumpsys = "  Media button session is app.morphe.android.youtube/YouTube playerlib/186 (userId=0)"
        self.assertTrue(is_youtube_media_button_active(dumpsys))

        music_dumpsys = "  Media button session is app.morphe.android.apps.youtube.music/YouTube playerlib/54"
        self.assertFalse(is_youtube_media_button_active(music_dumpsys))

    def test_parse_youtube_shorts_snapshot_json(self) -> None:
        snapshot = json.dumps(
            {
                "success": True,
                "data": {
                    "appBundleId": "app.morphe.android.youtube",
                    "nodes": [
                        {
                            "identifier": "app.morphe.android.youtube:id/reel_recycler",
                            "label": "",
                            "rect": {"x": 0, "y": 94, "width": 1080, "height": 2030},
                        },
                        {
                            "label": "화면 지우기",
                            "rect": {"x": 936, "y": 1055},
                        },
                        {
                            "label": "@겜담화A 채널로 이동",
                            "rect": {"x": 36, "y": 1884},
                        },
                        {
                            "label": "개발자에게 자유를 너무 많이 주면 생기는 일",
                            "rect": {"x": 36, "y": 1974},
                        },
                        {
                            "label": "다른 사용자 9.4천명과 함께 이 동영상에 좋아요 표시",
                            "rect": {"x": 936, "y": 1304},
                        },
                    ],
                },
            }
        )
        track = parse_youtube_snapshot_json(snapshot)
        self.assertIsNotNone(track)
        assert track is not None
        self.assertEqual(track.title, "개발자에게 자유를 너무 많이 주면 생기는 일")
        self.assertEqual(track.artist, "@겜담화A")
        self.assertEqual(track.display_text, "▶ 개발자에게 자유를 너무 많이 주면 생기는 일 — @겜담화A")

    def test_parse_youtube_snapshot_returns_none_outside_shorts(self) -> None:
        non_shorts = json.dumps(
            {
                "success": True,
                "data": {
                    "appBundleId": "app.morphe.android.youtube",
                    "nodes": [{"identifier": "home_feed", "label": "홈"}],
                },
            }
        )
        self.assertIsNone(parse_youtube_snapshot_json(non_shorts))

    def test_periodic_poll_does_not_call_snapshot(self) -> None:
        from media_monitor import MediaMonitorWorker

        dev = DeviceInfo(
            id="100.114.163.93:44875",
            name="SM S916N",
            platform="android",
            kind="device",
            booted=True,
        )
        dumpsys_no_title = """
  Media button session is app.morphe.android.youtube/YouTube playerlib/54 (userId=0)
      package=app.morphe.android.youtube
      state=PlaybackState {state=NONE(0), position=0}
      metadata: size=6, description=null, null, null
"""
        worker = MediaMonitorWorker()
        with (
            patch("media_monitor.resolve_adb_bin", return_value="/usr/bin/adb"),
            patch(
                "media_monitor.subprocess.run",
                return_value=subprocess.CompletedProcess(["adb"], 0, stdout=dumpsys_no_title, stderr=""),
            ),
            patch.object(worker, "_fetch_youtube_shorts_once") as mock_fetch,
        ):
            worker._poll_device(dev, allow_snapshot=False)
            mock_fetch.assert_not_called()

            worker._poll_device(dev, allow_snapshot=True)
            mock_fetch.assert_called_once_with(dev)


class SingleInstanceTests(unittest.TestCase):
    def test_second_instance_notifies_first_and_exits(self) -> None:
        import os
        import time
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


if __name__ == "__main__":
    unittest.main()
