from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from dler.core import (
    DlerError,
    DownloadManager,
    MediaInfo,
    build_download_command,
    cookie_args,
    cookie_summary,
    complete_path,
    fetch_info,
    format_seconds,
    guess_download_kind,
    load_config,
    parse_ytdlp_args_text,
    parse_progress,
    path_suggestions,
    prepare_cookie_file,
    progress_bar,
    read_url_file,
    resolve_cookie,
    save_config,
    shorten_url,
    resolve_output_dir,
)


FAKE_YTDLP = """#!/bin/sh
case " $* " in
  *" --version "*)
    printf '%s\\n' "fake-yt-dlp 1.0"
    ;;
  *" --dump-single-json "*)
    printf '%s\\n' '{"id":"abc123","title":"Test video","uploader":"Tester","duration":83,"webpage_url":"https://example.com/video","extractor_key":"Example","formats":[{"format_id":"1"},{"format_id":"2"}]}'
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
        self.assertEqual(progress_bar(0, 4), "----")
        self.assertEqual(progress_bar(50, 4), "##--")
        self.assertEqual(progress_bar(100, 4), "####")
        self.assertEqual(
            parse_progress("[download]  42.5% of 1GiB at 2MiB/s ETA 00:30"),
            (42.5, "2MiB/s", "00:30"),
        )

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

    def test_media_info_normalization(self) -> None:
        media = MediaInfo.from_ytdlp(
            {
                "id": "abc",
                "title": "Video",
                "channel": "Channel",
                "duration": 83,
                "webpage_url": "https://example.com/video",
                "extractor_key": "Example",
                "formats": [{}, {}],
            }
        )
        self.assertEqual(media.title, "Video")
        self.assertEqual(media.uploader, "Channel")
        self.assertEqual(media.duration, "1:23")
        self.assertEqual(media.format_count, 2)

    def test_fetch_info_uses_ytdlp_json(self) -> None:
        media = fetch_info(
            "https://example.com/video",
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertEqual(media.title, "Test video")
        self.assertEqual(media.duration, "1:23")
        self.assertEqual(media.format_count, 2)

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

    def test_download_command(self) -> None:
        command = build_download_command(
            "https://example.com/video",
            audio=True,
            output_dir=self.root,
            ytdlp=str(self.fake_ytdlp),
        )
        self.assertIn("--extract-audio", command)
        self.assertIn("--audio-format", command)
        self.assertEqual(command[command.index("--format") + 1], "ba/b")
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
        self.assertGreater(changes, 0)
        self.assertEqual(manager.active_count(), 0)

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

    def test_clear_finished(self) -> None:
        manager = DownloadManager(output_dir=self.root, ytdlp=str(self.fake_ytdlp))
        manager.download("https://example.com/video", "Video")
        self.assertTrue(manager.wait_for_idle(3))
        self.assertEqual(manager.clear_finished(), 1)
        self.assertEqual(manager.snapshot(), [])


if __name__ == "__main__":
    unittest.main()
