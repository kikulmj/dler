from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from dler import core as core_module
from dler.core import (
    DlerError,
    DownloadManager,
    MediaInfo,
    build_download_command,
    config_path,
    cookie_args,
    cookie_summary,
    complete_path,
    detect_default_browser,
    fetch_info,
    format_ytdlp_args,
    format_seconds,
    format_size,
    guess_download_kind,
    list_sessions,
    load_config,
    parse_destination_line,
    parse_ytdlp_args_text,
    parse_progress,
    parse_progress_details,
    path_suggestions,
    prepare_cookie_file,
    progress_bar,
    read_url_file,
    read_ytdlp_args,
    resolve_cookie,
    resolve_mode,
    resolve_output_dir,
    save_config,
    session_task_counts,
    shorten_url,
    ytdlp_config_path,
)


FAKE_YTDLP = """#!/bin/sh
case " $* " in
  *" --version "*)
    printf '%s\\n' "fake-yt-dlp 1.0"
    ;;
  *" --dump-single-json "*)
    printf '%s\\n' '{"id":"abc123","title":"Test video","uploader":"Tester","duration":83,"webpage_url":"https://example.com/video","extractor_key":"Example","filesize":1048576,"formats":[{"format_id":"1"},{"format_id":"2"}]}'
    ;;
  *)
    printf '%s\\n' '[download]   5.0% of 1MiB at 1.0MiB/s ETA 00:10'
    printf '%s\\n' '[download] 100% of 1MiB in 00:01'
    ;;
esac
exit 0
"""

SLEEP_YTDLP = """#!/bin/sh
case " $* " in
  *" --dump-single-json "*)
    printf '%s\\n' '{"title":"Slow video","webpage_url":"https://example.com/slow"}'
    ;;
esac
exec sleep 30
"""

SPARSE_SIZE_YTDLP = """#!/bin/sh
case " $* " in
  *" --dump-single-json "*)
    printf '%s\\n' '{"title":"Sparse size"}'
    ;;
  *)
    printf '%s\\n' '[download]   5.0% of 2MiB at 1.0MiB/s ETA 00:10'
    printf '%s\\n' '[download]   9.0% at 2.0MiB/s ETA 00:08'
    printf '%s\\n' '[download] 100% in 00:01'
    ;;
esac
exit 0
"""


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.fake_ytdlp = self.root / "yt-dlp"
        self._write_executable(self.fake_ytdlp, FAKE_YTDLP)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _write_executable(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def test_format_seconds(self) -> None:
        self.assertEqual(format_seconds(5), "0:05")
        self.assertEqual(format_seconds(83), "1:23")
        self.assertEqual(format_seconds(3723), "1:02:03")

    def test_progress_helpers(self) -> None:
        self.assertEqual(progress_bar(0, 4), "░░░░")
        self.assertEqual(progress_bar(50, 4), "██░░")
        self.assertEqual(progress_bar(100, 4), "████")
        self.assertEqual(progress_bar(30, 3), "▉░░")
        self.assertEqual(progress_bar(0, 4).count("█"), 0)
        self.assertEqual(
            parse_progress("[download]  42.5% of 1GiB at 2MiB/s ETA 00:30"),
            (42.5, "2MiB/s", "00:30"),
        )
        self.assertEqual(
            parse_progress_details(
                "[download]  42.5% of ~ 1.25GiB at 2MiB/s ETA 00:30"
            ),
            (42.5, "2MiB/s", "00:30", "1.25GiB"),
        )
        self.assertEqual(format_size(0), "0B")
        self.assertEqual(format_size(1536), "1.50KiB")
        self.assertEqual(format_size(1048576), "1.00MiB")

    def test_audio_url_detection(self) -> None:
        self.assertEqual(
            guess_download_kind("https://example.com/file.mp3"),
            "audio",
        )
        self.assertEqual(
            guess_download_kind("https://example.com/my%20audio.flac"),
            "audio",
        )
        self.assertEqual(
            guess_download_kind("https://example.com/watch?v=abc"),
            "video",
        )

    def test_shorten_url_keeps_host_and_filename(self) -> None:
        url = (
            "https://two.asmr.gay/d/asmr/"
            "%E4%B8%AD%E6%96%87%E9%9F%B3%E5%A3%B0/"
            "%E5%8D%97%E5%BE%81/060%20%20"
            "%E5%A5%B3%E5%AD%A6%E7%94%9F%E6%86%8B%E5%B0%BF"
            "%E8%B5%8C%E7%BA%A6.mp3"
        )
        shortened = shorten_url(url, 60)
        self.assertLessEqual(len(shortened), 60)
        self.assertIn("two.asmr.gay/…/", shortened)
        self.assertIn(".mp3", shortened)

    def test_read_url_file(self) -> None:
        url_file = self.root / "urls.txt"
        url_file.write_text(
            "\n".join(
                [
                    "# comment",
                    "https://example.com/video",
                    "",
                    "https://example.com/audio.mp3",
                    "https://example.com/video",
                ]
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            read_url_file(url_file),
            [
                "https://example.com/video",
                "https://example.com/audio.mp3",
            ],
        )

        bad_file = self.root / "bad.txt"
        bad_file.write_text("not-a-url\n", encoding="utf-8")
        with self.assertRaises(DlerError):
            read_url_file(bad_file)

    def test_read_url_file_rejects_directory(self) -> None:
        with self.assertRaises(DlerError) as caught:
            read_url_file(self.root)
        self.assertIn("URL list file", str(caught.exception))
        self.assertNotIn("not found", str(caught.exception))

    def test_path_completion(self) -> None:
        (self.root / "alpha-one.txt").write_text("", encoding="utf-8")
        (self.root / "alpha-two.txt").write_text("", encoding="utf-8")
        (self.root / "beta.txt").write_text("", encoding="utf-8")
        self.assertEqual(
            complete_path(str(self.root / "alpha")),
            str(self.root / "alpha-"),
        )
        self.assertEqual(
            complete_path(str(self.root / "beta")),
            str(self.root / "beta.txt"),
        )

    def test_path_suggestions_handle_typos(self) -> None:
        downloads = self.root / "Downloads"
        downloads.mkdir()
        files = self.root / "files"
        files.mkdir()
        (files / "cookies.json").write_text("[]", encoding="utf-8")
        self.assertEqual(
            path_suggestions(str(self.root / "Downlaod"), directories_only=True),
            [downloads],
        )
        self.assertEqual(
            path_suggestions(str(files) + os.sep),
            [files / "cookies.json"],
        )

    def test_path_suggestions_can_page_beyond_ten_entries(self) -> None:
        files = self.root / "many-files"
        files.mkdir()
        for index in range(15):
            (files / f"urls-{index:02d}.txt").write_text(
                "",
                encoding="utf-8",
            )
        self.assertEqual(
            len(path_suggestions(str(files) + os.sep, limit=100)),
            15,
        )

    def test_media_info_normalization(self) -> None:
        media = MediaInfo.from_ytdlp(
            {
                "id": "abc",
                "title": "Video",
                "channel": "Channel",
                "duration": 83,
                "webpage_url": "https://example.com/video",
                "extractor_key": "Example",
                "filesize": 1048576,
                "formats": [{}, {}],
            }
        )
        self.assertEqual(media.title, "Video")
        self.assertEqual(media.uploader, "Channel")
        self.assertEqual(media.duration, "1:23")
        self.assertEqual(media.format_count, 2)
        self.assertEqual(media.size, "1.00MiB")

    def test_fetch_info_uses_ytdlp_json(self) -> None:
        media = fetch_info(
            "https://example.com/video",
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertEqual(media.title, "Test video")
        self.assertEqual(media.duration, "1:23")
        self.assertEqual(media.format_count, 2)
        self.assertEqual(media.size, "1.00MiB")

    def test_cookie_path_persists_in_xdg_config(self) -> None:
        cookie_file = self.root / "cookies.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tTRUE\t0\tSID\tsecret\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config")}):
            save_config({"cookie": str(cookie_file)})
            config = load_config()
            self.assertEqual(resolve_cookie(None, config), str(cookie_file.resolve()))

    def test_output_directory_persists_in_xdg_config(self) -> None:
        output = self.root / "saved-downloads"
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config")}):
            save_config({"download_dir": str(output)})
            config = load_config()
            self.assertEqual(resolve_output_dir(None, config), output.resolve())

    def test_json_cookie_is_converted_for_ytdlp(self) -> None:
        cookie_file = self.root / "cookies.json"
        cookie_file.write_text(
            json.dumps(
                {
                    "cookies": [
                        {
                            "domain": ".example.com",
                            "hostOnly": False,
                            "name": "SID",
                            "path": "/",
                            "secure": True,
                            "expirationDate": 1900000000,
                            "value": "secret",
                        },
                        {
                            "domain": "example.com",
                            "hostOnly": True,
                            "name": "theme",
                            "path": "/",
                            "secure": False,
                            "session": True,
                            "value": "dark",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(cookie_summary(cookie_file), "JSON · 2 cookies")
        converted = prepare_cookie_file(cookie_file)
        self.assertTrue(converted.exists())
        converted_text = converted.read_text(encoding="utf-8")
        self.assertIn("# Netscape HTTP Cookie File", converted_text)
        self.assertIn("\tSID\tsecret", converted_text)
        self.assertIn("\ttheme\tdark", converted_text)
        self.assertEqual(cookie_args(str(cookie_file)), ["--cookies", str(converted)])

    def test_ytdlp_setup_parser(self) -> None:
        self.assertEqual(
            parse_ytdlp_args_text(
                "# comment\n"
                "--limit-rate 5M\n"
                '--proxy "http://127.0.0.1:7890"\n'
            ),
            ["--limit-rate", "5M", "--proxy", "http://127.0.0.1:7890"],
        )
        with self.assertRaises(DlerError):
            parse_ytdlp_args_text("not an option\n")

    def test_ytdlp_args_render_one_option_group_per_line(self) -> None:
        args = [
            "--format",
            "bv*+ba/b",
            "--cookies-from-browser",
            "firefox",
            "--output",
            "/tmp/%(title)s.%(ext)s",
            "--limit-rate",
            "5M",
        ]
        rendered = format_ytdlp_args(args)
        self.assertEqual(
            rendered,
            "--format bv*+ba/b\n"
            "--cookies-from-browser firefox\n"
            "--output /tmp/%(title)s.%(ext)s\n"
            "--limit-rate 5M\n",
        )
        self.assertEqual(parse_ytdlp_args_text(rendered), args)

    def test_cli_and_setup_share_one_raw_ytdlp_args_file(self) -> None:
        with patch.dict(
            os.environ,
            {"XDG_CONFIG_HOME": str(self.root / "shared-config")},
        ):
            path = ytdlp_config_path()
            path.parent.mkdir(parents=True)
            path.write_text(
                "--limit-rate 5M\n--proxy http://127.0.0.1:7890\n",
                encoding="utf-8",
            )
            self.assertNotEqual(path, config_path())
            self.assertEqual(
                read_ytdlp_args(),
                [
                    "--limit-rate",
                    "5M",
                    "--proxy",
                    "http://127.0.0.1:7890",
                ],
            )

    def test_json_ytdlp_args_migrate_to_raw_args_file(self) -> None:
        config_root = self.root / "shared-config"
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_root)}):
            save_config(
                {"ytdlp_args": ["--proxy", "http://127.0.0.1:7890"]}
            )
            self.assertEqual(
                read_ytdlp_args(),
                ["--proxy", "http://127.0.0.1:7890"],
            )
            self.assertEqual(
                ytdlp_config_path().read_text(encoding="utf-8").strip(),
                "--proxy http://127.0.0.1:7890",
            )

    def test_json_ytdlp_text_migrates_without_comments(self) -> None:
        with patch.dict(
            os.environ,
            {"XDG_CONFIG_HOME": str(self.root / "shared-config")},
        ):
            save_config(
                {
                    "ytdlp_args_text": (
                        "# One yt-dlp option argument group per line.\n"
                        "# Example:\n"
                        "--limit-rate 5M\n"
                    )
                }
            )
            self.assertEqual(read_ytdlp_args(), ["--limit-rate", "5M"])
            self.assertEqual(
                ytdlp_config_path().read_text(encoding="utf-8"),
                "--limit-rate 5M\n",
            )

    def test_download_command(self) -> None:
        command = build_download_command(
            "https://example.com/video",
            audio=True,
            audio_quality="2",
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertIn("--extract-audio", command)
        self.assertIn("--audio-format", command)
        self.assertEqual(command[command.index("--format") + 1], "ba/b")
        self.assertEqual(command[command.index("--audio-quality") + 1], "2")
        self.assertEqual(command[-1], "https://example.com/video")
        video_command = build_download_command(
            "https://example.com/video",
            output_dir=self.root,
            extra_ytdlp_args=["--limit-rate", "5M"],
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertEqual(
            video_command[video_command.index("--format") + 1],
            "bv*+ba/b",
        )
        self.assertIn("--limit-rate", video_command)

    def test_download_command_browser_cookie(self) -> None:
        command = build_download_command(
            "https://example.com/video",
            output_dir=self.root,
            browser="firefox",
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertIn("--cookies-from-browser", command)
        self.assertEqual(
            command[command.index("--cookies-from-browser") + 1], "firefox"
        )
        cookie_file = self.root / "cookies.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tTRUE\t0\tSID\tsecret\n",
            encoding="utf-8",
        )
        with_file = build_download_command(
            "https://example.com/video",
            output_dir=self.root,
            cookie_path=str(cookie_file),
            browser="firefox",
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertNotIn("--cookies-from-browser", with_file)
        self.assertIn("--cookies", with_file)

    def test_chromium_cookie_uses_gnome_keyring(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/test-bus"},
            ),
            patch.object(core_module.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(core_module.subprocess, "run") as run,
        ):
            command = build_download_command(
                "https://example.com/video",
                output_dir=self.root,
                browser="chromium",
                ytdlp=str(self.fake_ytdlp),
            )
        self.assertEqual(
            command[command.index("--cookies-from-browser") + 1],
            "chromium+gnomekeyring",
        )
        run.assert_called_once()

    def test_resolve_mode(self) -> None:
        spec = resolve_mode("video-1080", "https://example.com/v")
        self.assertEqual(spec.kind, "video")
        self.assertEqual(
            spec.format_selector, "bv*[height<=1080]+ba/b[height<=1080]"
        )
        audio = resolve_mode("auto", "https://example.com/song.mp3")
        self.assertEqual(audio.kind, "audio")
        self.assertEqual(audio.format_selector, "")
        self.assertEqual(audio.audio_quality, "0")
        high = resolve_mode("audio-high", "https://example.com/song.mp3")
        self.assertEqual(high.kind, "audio")
        self.assertEqual(high.audio_quality, "2")
        video = resolve_mode("auto", "https://example.com/watch?v=1")
        self.assertEqual(video.kind, "video")
        with self.assertRaises(DlerError):
            resolve_mode("nonsense", "https://example.com/v")

    def test_detect_default_browser(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="firefox.desktop\n")

        class FakeRun:
            def __init__(self) -> None:
                self.calls: list[Any] = []

            def __call__(self, argv, **kwargs):
                self.calls.append(argv)
                return completed

        fake = FakeRun()
        with patch.object(core_module.subprocess, "run", fake), patch.dict(
            os.environ, {}, clear=False
        ):
            os.environ.pop("DLER_BROWSER_COOKIE", None)
            self.assertEqual(detect_default_browser({}), "firefox")
            self.assertEqual(
                detect_default_browser({"browser": "brave"}), "brave"
            )
            self.assertEqual(detect_default_browser({"browser": ""}), None)
        with patch.dict(os.environ, {"DLER_BROWSER_COOKIE": "chrome"}):
            self.assertEqual(detect_default_browser({}), "chrome")

        unknown = subprocess.CompletedProcess([], 0, stdout="lynx.desktop\n")
        with patch.object(core_module.subprocess, "run", lambda *a, **k: unknown):
            self.assertEqual(detect_default_browser({}), None)

    def test_detect_default_browser_resolves_omarchy_wrapper(self) -> None:
        def fake_run(argv, **kwargs):
            del kwargs
            if argv[:2] == ["xdg-settings", "get"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="omarchy-browser.desktop\n"
                )
            if argv[0] == "omarchy-cmd-default-browser":
                return subprocess.CompletedProcess(
                    argv, 0, stdout="chromium.desktop\n"
                )
            return subprocess.CompletedProcess(argv, 1, stdout="")

        with patch.object(core_module.subprocess, "run", fake_run):
            self.assertEqual(detect_default_browser({}), "chromium")


    def test_download_queue_completes(self) -> None:
        changes = 0

        def on_change() -> None:
            nonlocal changes
            changes += 1

        manager = DownloadManager(
            output_dir=self.root,
            on_change=on_change,
            ytdlp=str(self.fake_ytdlp),
        )
        task_id = manager.download(
            "https://example.com/video",
            "Test video",
            "video",
        )
        self.assertTrue(manager.wait_for_idle(3))
        task = manager.snapshot()[0]
        self.assertEqual(task["id"], task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["progress"], 100.0)
        self.assertEqual(task["size"], "1MiB")
        self.assertGreater(changes, 0)
        self.assertEqual(manager.active_count(), 0)

    def test_queued_titles_resolve_in_background(self) -> None:
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
            resolve_titles=True,
        )
        try:
            manager.add(
                "https://example.com/video", "https://example.com/video"
            )
            deadline = time.time() + 5
            title = ""
            size = ""
            while time.time() < deadline:
                task = manager.snapshot()[0]
                title = task["title"]
                size = task["size"]
                if title == "Test video" and size:
                    break
                time.sleep(0.05)
            self.assertEqual(title, "Test video")
            self.assertEqual(size, "~1.00MiB")
        finally:
            manager.close()

    def test_download_keeps_size_when_progress_line_omits_it(self) -> None:
        sparse = self.root / "sparse-yt-dlp"
        self._write_executable(sparse, SPARSE_SIZE_YTDLP)
        manager = DownloadManager(output_dir=self.root, ytdlp=str(sparse))
        manager.download("https://example.com/video", "Sparse size")
        self.assertTrue(manager.wait_for_idle(3))
        task = manager.snapshot()[0]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["size"], "2MiB")

    def test_session_persists_and_restores_size(self) -> None:
        session_root = self.root / "size-sessions"
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
            session_dir=session_root,
        )
        manager.download("https://example.com/video", "Test video")
        self.assertTrue(manager.wait_for_idle(3))
        sessions = list_sessions(session_root)
        self.assertEqual(sessions[0]["tasks"][0]["size"], "1MiB")

        restored = DownloadManager(
            output_dir=self.root, ytdlp=str(self.fake_ytdlp)
        )
        restored.restore_session(sessions[0]["tasks"], auto_start=False)
        task = restored.snapshot()[0]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["size"], "1MiB")

    def test_cancel_does_not_leave_active_process(self) -> None:
        slow = self.root / "slow-yt-dlp"
        self._write_executable(slow, SLEEP_YTDLP)
        manager = DownloadManager(output_dir=self.root, ytdlp=str(slow))
        task_id = manager.download(
            "https://example.com/slow",
            "Slow video",
            "audio",
        )

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            task = manager.snapshot()[0]
            if task["status"] in {"starting", "downloading"}:
                break
            time.sleep(0.01)
        self.assertTrue(manager.cancel(task_id))
        self.assertTrue(manager.wait_for_idle(3))
        task = manager.snapshot()[0]
        self.assertEqual(task["status"], "cancelled")
        self.assertEqual(manager.active_count(), 0)

    def test_remove_active_task_cancels_and_deletes_it(self) -> None:
        slow = self.root / "slow-yt-dlp"
        self._write_executable(slow, SLEEP_YTDLP)
        manager = DownloadManager(output_dir=self.root, ytdlp=str(slow))
        task_id = manager.download(
            "https://example.com/slow",
            "Slow video",
            "audio",
        )

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            task = manager.snapshot()[0]
            if task["status"] in {"starting", "downloading"}:
                break
            time.sleep(0.01)
        self.assertTrue(manager.remove(task_id))
        self.assertTrue(manager.wait_for_idle(3))
        self.assertEqual(manager.snapshot(), [])
        self.assertEqual(manager.active_count(), 0)

    def test_pause_and_resume_single_active_task(self) -> None:
        slow = self.root / "slow-yt-dlp"
        self._write_executable(slow, SLEEP_YTDLP)
        manager = DownloadManager(output_dir=self.root, ytdlp=str(slow))
        task_id = manager.download(
            "https://example.com/slow",
            "Slow video",
            "audio",
        )

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            task = manager.snapshot()[0]
            if task["status"] == "downloading":
                break
            time.sleep(0.01)
        self.assertTrue(manager.pause(task_id))
        self.assertEqual(manager.snapshot()[0]["status"], "paused")
        self.assertEqual(manager.paused_count(), 1)
        self.assertTrue(manager.resume(task_id))
        self.assertEqual(manager.snapshot()[0]["status"], "downloading")
        self.assertTrue(manager.remove(task_id))
        self.assertTrue(manager.wait_for_idle(3))
        self.assertEqual(manager.snapshot(), [])

    def test_pause_and_resume_entire_queue(self) -> None:
        slow = self.root / "slow-yt-dlp"
        self._write_executable(slow, SLEEP_YTDLP)
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(slow),
            max_concurrent=1,
        )
        first = manager.add("https://example.com/one", "One", "video")
        manager.add("https://example.com/two", "Two", "video")
        manager.start_all()

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if manager.snapshot()[0]["status"] == "downloading":
                break
            time.sleep(0.01)
        self.assertEqual(manager.pause_all(), 2)
        self.assertEqual(
            [task["status"] for task in manager.snapshot()],
            ["paused", "paused"],
        )
        self.assertEqual(manager.pause_all(), 0)
        self.assertEqual(manager.resume_all(), 2)
        self.assertEqual(
            [task["status"] for task in manager.snapshot()],
            ["downloading", "queued"],
        )
        self.assertTrue(manager.remove(first))
        manager.close()

    def test_pause_all_with_hundred_queued_tasks(self) -> None:
        slow = self.root / "slow-yt-dlp"
        self._write_executable(slow, SLEEP_YTDLP)
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(slow),
            max_concurrent=3,
        )
        for index in range(100):
            manager.add(
                f"https://example.com/{index}",
                f"Video {index}",
                "video",
            )
        manager.start_all()

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            downloading = sum(
                task["status"] == "downloading"
                for task in manager.snapshot()
            )
            if downloading == 3:
                break
            time.sleep(0.01)
        self.assertEqual(manager.pause_all(), 100)
        self.assertEqual(manager.paused_count(), 100)
        self.assertEqual(manager.active_count(), 3)
        self.assertTrue(
            all(task["status"] == "paused" for task in manager.snapshot())
        )
        self.assertEqual(manager.pause_all(), 0)
        self.assertEqual(manager.resume_all(), 100)
        self.assertEqual(
            sum(
                task["status"] in {"starting", "downloading"}
                for task in manager.snapshot()
            ),
            3,
        )
        manager.close()

    def test_failed_command_construction_releases_queue_slot(self) -> None:
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
            cookie_path=str(self.root / "missing-cookies.txt"),
            max_concurrent=1,
        )
        manager.download("https://example.com/one", "One")
        self.assertTrue(manager.wait_for_idle(3))
        task = manager.snapshot()[0]
        self.assertEqual(task["status"], "error")
        self.assertIn("Could not start yt-dlp", task["error"])
        # The slot must be free again for the next task.
        manager.cookie_path = None
        manager.download("https://example.com/two", "Two")
        self.assertTrue(manager.wait_for_idle(3))
        statuses = [item["status"] for item in manager.snapshot()]
        self.assertEqual(statuses, ["error", "completed"])
        manager.close()

    def test_parse_destination_line(self) -> None:
        self.assertEqual(
            parse_destination_line("[download] Destination: /tmp/a b.mp4"),
            "/tmp/a b.mp4",
        )
        self.assertEqual(
            parse_destination_line("[ExtractAudio] Destination: /tmp/a.mp3"),
            "/tmp/a.mp3",
        )
        self.assertEqual(
            parse_destination_line('[Merger] Merging formats into "/tmp/a.mkv"'),
            "/tmp/a.mkv",
        )
        self.assertEqual(
            parse_destination_line(
                "[download] /tmp/a.mp4 has already been downloaded"
            ),
            "/tmp/a.mp4",
        )
        self.assertEqual(parse_destination_line("[download]  50% of 1MiB"), "")

    def test_save_config_writes_private_file(self) -> None:
        with patch.dict(
            os.environ, {"XDG_CONFIG_HOME": str(self.root / "config")}
        ):
            save_config({"mode": "video-best"})
            mode = config_path().stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_clear_finished(self) -> None:
        manager = DownloadManager(output_dir=self.root, ytdlp=str(self.fake_ytdlp))
        manager.download("https://example.com/video", "Video")
        self.assertTrue(manager.wait_for_idle(3))
        self.assertEqual(manager.clear_finished(), 1)
        self.assertEqual(manager.snapshot(), [])

    def test_clear_finished_keeps_pending_and_active_tasks(self) -> None:
        manager = DownloadManager(output_dir=self.root, ytdlp=str(self.fake_ytdlp))
        pending = manager.add("https://example.com/pending", "Pending")
        manager.download("https://example.com/video", "Video")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if any(
                task["status"] == "completed"
                for task in manager.snapshot()
            ):
                break
            time.sleep(0.02)
        self.assertEqual(manager.clear_finished(), 1)
        self.assertEqual(
            [task["id"] for task in manager.snapshot()],
            [pending],
        )

    def test_session_persistence_lists_previous_sessions(self) -> None:
        session_root = self.root / "sessions"
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
            session_dir=session_root,
        )
        manager.add("https://example.com/one", "One")
        manager.add("https://example.com/two", "Two", kind="audio")

        sessions = list_sessions(session_root)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(
            [task["url"] for task in sessions[0]["tasks"]],
            ["https://example.com/one", "https://example.com/two"],
        )
        self.assertEqual(session_task_counts(sessions[0]), (2, 0))
        self.assertEqual(
            list_sessions(session_root, exclude_id=manager.session_id),
            [],
        )

    def test_empty_session_is_not_persisted(self) -> None:
        session_root = self.root / "empty-sessions"
        manager = DownloadManager(
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
            session_dir=session_root,
        )
        manager.close()
        self.assertEqual(list_sessions(session_root), [])

    def test_restore_session_shows_finished_and_skips_duplicates(self) -> None:
        manager = DownloadManager(output_dir=self.root, ytdlp=str(self.fake_ytdlp))
        manager.add("https://example.com/existing", "Existing")
        records = [
            {"url": "https://example.com/done", "status": "completed"},
            {"url": "https://example.com/existing", "status": "paused"},
            {"url": "https://example.com/resume", "status": "downloading"},
            {"url": "https://example.com/failed", "status": "error", "error": "boom"},
            {"url": "https://example.com/queued", "status": "queued"},
        ]
        restored, finished, duplicates = manager.restore_session(
            records, auto_start=False
        )
        self.assertEqual((restored, finished, duplicates), (4, 1, 1))
        tasks = {task["url"]: task for task in manager.snapshot()}
        self.assertEqual(tasks["https://example.com/done"]["status"], "completed")
        self.assertEqual(tasks["https://example.com/done"]["progress"], 100.0)
        self.assertEqual(tasks["https://example.com/resume"]["status"], "pending")
        self.assertEqual(tasks["https://example.com/failed"]["status"], "error")
        self.assertEqual(tasks["https://example.com/queued"]["status"], "pending")


if __name__ == "__main__":
    unittest.main()
