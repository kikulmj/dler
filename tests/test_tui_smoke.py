from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from dler import __version__
from dler.theme import (
    BACKGROUND,
    DARK_ROLE_RGB,
    ERROR,
    LIGHT_ROLE_RGB,
    TEXT,
    nearest_xterm_color,
    palette_for_background,
    parse_osc_background,
    parse_hex_color,
    terminal_background,
)
from dler.core import DEFAULT_MODE
from dler.tui import (
    BANG_COMMANDS,
    CONTENT_MAX_WIDTH,
    QUALITY_ALIASES,
    SLASH_COMMANDS,
    DlerTUI,
    content_bounds,
    display_width,
    fit_text,
    palette_window,
    progress_segments,
    queue_row_selected,
    queue_window,
)


ROOT = Path(__file__).resolve().parents[1]
ANSI_RE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\([A-Z0-9]")


class QueueWindowTests(unittest.TestCase):
    def test_follows_active_item_in_long_queue(self) -> None:
        tasks = [
            {"status": "completed" if index < 80 else "queued"}
            for index in range(100)
        ]
        tasks[85]["status"] = "downloading"
        start, selected = queue_window(tasks, 99, 5, True)
        self.assertEqual((start, selected), (85, 85))

        tasks[85]["status"] = "completed"
        tasks[50]["status"] = "paused"
        start, selected = queue_window(tasks, 99, 5, True)
        self.assertEqual((start, selected), (50, 50))

    def test_manual_selection_keeps_visible_window(self) -> None:
        tasks = [{"status": "completed"} for _ in range(100)]
        start, selected = queue_window(tasks, 45, 5, False)
        self.assertEqual((start, selected), (41, 45))

        start, selected = queue_window(tasks, 99, 5, True)
        self.assertEqual((start, selected), (95, 99))

    def test_queue_highlight_only_exists_in_queue_mode(self) -> None:
        self.assertFalse(queue_row_selected(False, 2, 2))
        self.assertTrue(queue_row_selected(True, 2, 2))
        self.assertFalse(queue_row_selected(True, 1, 2))

    def test_queue_p_plays_selected_url(self) -> None:
        class Manager:
            def snapshot(self) -> list[dict]:
                return [{"id": "abc", "url": "https://example.com/video"}]

        interface = object.__new__(DlerTUI)
        interface.manager = Manager()
        interface.selected = 0
        played: list[str] = []
        interface._play = played.append
        interface._handle_queue_key("p")
        self.assertEqual(played, ["https://example.com/video"])


class DisplayLayoutTests(unittest.TestCase):
    def test_content_column_is_centered_and_capped(self) -> None:
        self.assertEqual(content_bounds(80), (0, 80))
        self.assertEqual(content_bounds(120), (5, CONTENT_MAX_WIDTH))
        self.assertEqual(content_bounds(200), (45, CONTENT_MAX_WIDTH))

    def test_wide_text_is_measured_in_terminal_cells(self) -> None:
        self.assertEqual(display_width("中文"), 4)
        self.assertEqual(display_width("a中"), 3)
        clipped = fit_text("中文测试标题", 7)
        self.assertLessEqual(display_width(clipped), 7)
        self.assertTrue(clipped.endswith("…"))

    def test_progress_bar_uses_spec_glyphs(self) -> None:
        self.assertEqual(progress_segments(0, 8), ("", "────────"))
        self.assertEqual(progress_segments(50, 8), ("━━━╸", "────"))
        self.assertEqual(progress_segments(100, 8), ("━━━━━━━━", ""))

    def test_command_panel_has_exact_command_set(self) -> None:
        self.assertEqual(
            list(SLASH_COMMANDS),
            [
                "/url",
                "/cookie",
                "/output",
                "/import",
                "/quality",
                "/queue",
                "/clear",
                "/doctor",
                "/help",
                "/quit",
            ],
        )

    def test_editor_palette_has_no_duplicate_cookie_command(self) -> None:
        self.assertEqual(list(BANG_COMMANDS), ["!cookie", "!setup"])

    def test_palette_is_fixed_height_and_scrolls(self) -> None:
        self.assertEqual(palette_window(100, 0), (0, 10))
        self.assertEqual(palette_window(100, 9), (0, 10))
        self.assertEqual(palette_window(100, 10), (1, 10))
        self.assertEqual(palette_window(100, 99), (90, 10))
        self.assertEqual(palette_window(4, 3), (0, 4))

    def test_default_quality_is_best_video(self) -> None:
        self.assertEqual(DEFAULT_MODE, "video-best")
        self.assertEqual(QUALITY_ALIASES["best"], "video-best")

    def test_quality_command_persists_short_names(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.download_mode = DEFAULT_MODE
        interface.url = ""
        interface._log = lambda text, style="info": None
        with patch("dler.tui.save_config") as save:
            interface._configure_quality("1080p")
        self.assertEqual(interface.download_mode, "video-1080")
        save.assert_called_once_with({"mode": "video-1080"})

    def test_setup_editor_includes_active_settings(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.download_mode = "video-1080"
        interface.output_dir = Path("/tmp/output")
        interface.cookie_path = None
        interface.browser_cookie = "firefox"
        synced = interface._sync_setup_editor_content("")
        self.assertIn("# [dler settings:begin]", synced)
        self.assertIn("video 1080p (video-1080)", synced)
        self.assertIn("/tmp/output", synced)
        self.assertIn("auto · firefox browser", synced)
        self.assertEqual(synced.count("# [dler settings:begin]"), 1)
        self.assertEqual(
            interface._sync_setup_editor_content(synced).count(
                "# [dler settings:begin]"
            ),
            1,
        )

    def test_palette_falls_back_to_nearest_xterm_256_color(self) -> None:
        self.assertEqual(nearest_xterm_color(TEXT), 255)
        self.assertIn(nearest_xterm_color(BACKGROUND), {233, 234, 235})
        self.assertNotEqual(nearest_xterm_color(ERROR), nearest_xterm_color(TEXT))

    def test_palette_adapts_to_terminal_background(self) -> None:
        light = parse_hex_color("#FEF7F2")
        self.assertEqual(palette_for_background(light), LIGHT_ROLE_RGB)
        self.assertEqual(palette_for_background(BACKGROUND), DARK_ROLE_RGB)
        self.assertLess(LIGHT_ROLE_RGB["text"][0], LIGHT_ROLE_RGB["bg"][0])
        self.assertEqual(
            terminal_background({"BACKGROUND": "#FEF7F2"}),
            light,
        )
        self.assertIs(
            palette_for_background(
                terminal_background({"FOREGROUND": "#D9DCE0"})
            ),
            DARK_ROLE_RGB,
        )

    def test_osc_background_response_is_parsed(self) -> None:
        self.assertEqual(
            parse_osc_background(b"\x1b]11;rgb:ffff/ffff/ffff\x07"),
            (255, 255, 255),
        )
        self.assertEqual(
            parse_osc_background(b"\x1b]11;rgb:0000/0000/0000\x1b\\"),
            (0, 0, 0),
        )

    def test_text_uses_absolute_terminal_columns(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.writes: list[tuple[int, int, str]] = []

            def getmaxyx(self) -> tuple[int, int]:
                return 2, 200

            def addnstr(
                self,
                y: int,
                x: int,
                text: str,
                length: int,
                attr: int,
            ) -> None:
                del length, attr
                self.writes.append((y, x, text))

        interface = object.__new__(DlerTUI)
        interface.screen = screen = Screen()
        interface._origin_x = 45
        interface._content_width = 110
        interface.colors = {}
        interface._add(0, 1, "中A", "text")
        self.assertEqual(screen.writes, [(0, 46, "中A")])

    def test_resize_syncs_curses_geometry(self) -> None:
        class Screen:
            def getmaxyx(self) -> tuple[int, int]:
                return 32, 120

        interface = object.__new__(DlerTUI)
        interface.screen = Screen()
        interface._ui_dirty = False
        with (
            patch(
                "dler.tui.os.get_terminal_size",
                return_value=os.terminal_size((80, 30)),
            ),
            patch("dler.tui.curses.resizeterm") as resize,
        ):
            interface._sync_terminal_size()
        resize.assert_called_once_with(30, 80)
        self.assertTrue(interface._ui_dirty)

    def test_finished_download_clears_context_url(self) -> None:
        class Manager:
            def snapshot(self) -> list[dict]:
                return [
                    {
                        "id": "one",
                        "url": "https://example.com/video",
                        "title": "Video",
                        "status": "completed",
                        "progress": 100.0,
                        "speed": "",
                        "eta": "",
                        "error": "",
                    }
                ]

        interface = object.__new__(DlerTUI)
        interface.manager = Manager()
        interface.context_url = "https://example.com/video"
        interface.context_urls = {"https://example.com/video"}
        interface.context_seen_tasks = True
        interface.seen_statuses = {}
        interface._task_signature = ()
        interface._ui_dirty = False
        messages: list[tuple[str, str]] = []
        interface._log = lambda text, style="info": messages.append((text, style))
        interface._poll_tasks()
        self.assertEqual(interface.context_url, "")
        self.assertEqual(interface.context_urls, set())

    def test_context_stays_until_a_task_exists(self) -> None:
        class Manager:
            def snapshot(self) -> list[dict]:
                return []

        interface = object.__new__(DlerTUI)
        interface.manager = Manager()
        interface.context_url = "https://example.com/video"
        interface.context_urls = {"https://example.com/video"}
        interface.context_seen_tasks = False
        interface.seen_statuses = {}
        interface._task_signature = ()
        interface._ui_dirty = False
        interface._log = lambda text, style="info": None
        interface._poll_tasks()
        self.assertEqual(
            interface.context_url,
            "https://example.com/video",
        )


class TuiSmokeTest(unittest.TestCase):
    def test_command_composer_and_editors(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            bin_path = temp_path / "bin"
            bin_path.mkdir()
            ytdlp = bin_path / "yt-dlp"
            ytdlp.write_text(
                """#!/bin/sh
case " $* " in
  *" --dump-single-json "*)
    printf '%s\\n' '{"title":"TUI test video","uploader":"Terminal","duration_string":"1:00","webpage_url":"https://example.com/video"}'
    ;;
  *"slow.mp4"*)
    sleep 30
    ;;
  *)
    printf '%s\\n' "$*" >> "$DLER_TEST_DOWNLOAD_LOG"
    printf '%s\\n' '[download] 100% of 1MiB in 00:01'
    ;;
esac
exit 0
""",
                encoding="utf-8",
            )
            ytdlp.chmod(0o755)

            cookie_file = temp_path / "cookies.json"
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
                                "session": True,
                                "value": "dark",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )

            master, slave = pty.openpty()
            fcntl.ioctl(
                slave,
                termios.TIOCSWINSZ,
                struct.pack("HHHH", 32, 120, 0, 0),
            )
            env = os.environ.copy()
            env.update(
                {
                    "TERM": "xterm-256color",
                    "PYTHONPATH": str(ROOT),
                    "XDG_CONFIG_HOME": str(temp_path / "config"),
                    "XDG_CACHE_HOME": str(temp_path / "cache"),
                    "DLER_DOWNLOAD_DIR": str(temp_path / "downloads"),
                    "DLER_TEST_DOWNLOAD_LOG": str(temp_path / "download.log"),
                    "PATH": f"{bin_path}:{env.get('PATH', '')}",
                }
            )
            process = subprocess.Popen(
                [sys.executable, "-m", "dler", "tui"],
                cwd=ROOT,
                env=env,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
            )
            os.close(slave)
            output = bytearray()

            def rendered() -> str:
                return ANSI_RE.sub(b"", output).decode("utf-8", "replace")

            def read_until(needle: bytes, timeout: float = 8.0) -> bool:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    readable, _, _ = select.select([master], [], [], 0.1)
                    if readable:
                        try:
                            output.extend(os.read(master, 65536))
                        except OSError:
                            break
                    if needle in ANSI_RE.sub(b"", output):
                        return True
                return False

            def send(value: str) -> None:
                os.write(master, value.encode())

            try:
                self.assertTrue(read_until(b"[URL]"))
                self.assertIn(f"dler {__version__}", rendered())
                self.assertIn("DOWNLOADS", rendered())
                self.assertIn("No downloads yet", rendered())
                self.assertIsNone(process.poll())

                send("/quality audio\n")
                self.assertTrue(read_until(b"audio best"))
                send("https://example.com/audio.mp3\n")
                self.assertTrue(
                    read_until(
                        b"Started audio best download: "
                        b"https://example.com/audio.mp3"
                    )
                )
                self.assertTrue(read_until(b"TUI test video"))
                self.assertTrue(read_until(b"Completed: TUI test video"))
                download_log = (temp_path / "download.log").read_text(encoding="utf-8")
                self.assertIn("--extract-audio", download_log)
                send("/clear\n")
                self.assertTrue(
                    read_until(b"Cleared 1 finished download"),
                    rendered()[-4000:],
                )
                self.assertIn("0 total · 0 active", rendered())

                send("/")
                self.assertTrue(read_until(b"configured quality"))
                self.assertTrue(read_until(b"set cookie file path"))
                os.write(master, b"\x1bOB")
                time.sleep(0.1)
                send("\n")
                send(f"{cookie_file}\n")
                self.assertTrue(read_until(b"JSON"))
                self.assertTrue(read_until(b"2 cookies"))

                send("!")
                self.assertTrue(read_until(b"open the Cookie text editor"))
                send("cookie\n")
                self.assertTrue(read_until(b"COOKIE EDITOR"))
                self.assertTrue(read_until(b'"domain"'))
                send("\x1b")
                self.assertTrue(read_until(b"Editor closed"))

                send("!setup\n")
                self.assertTrue(read_until(b"YT-DLP SETUP"))
                send("--limit-rate 5M\n")
                send("\x13")
                self.assertTrue(read_until(b"Saved yt-dlp setup"))
                send("\x1b")
                self.assertTrue(read_until(b"Editor closed"))

                url_file = temp_path / "urls.txt"
                url_file.write_text(
                    "https://example.com/one.mp3\n"
                    "https://example.com/two.mp3\n",
                    encoding="utf-8",
                )
                send(f"/import {url_file}\n")
                self.assertTrue(read_until(b"Imported 2 URL(s)"))
                time.sleep(0.3)
                download_log = (temp_path / "download.log").read_text(encoding="utf-8")
                self.assertIn("--limit-rate 5M", download_log)

                config_path = temp_path / "config" / "dler" / "config.json"

                def read_config() -> dict:
                    if not config_path.exists():
                        return {}
                    try:
                        return json.loads(config_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        return {}

                def wait_config(key: str, value, timeout: float = 3.0) -> bool:
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        if read_config().get(key) == value:
                            return True
                        time.sleep(0.05)
                    return False

                send("/mode\n")
                self.assertTrue(read_until(b"options:"))
                send("/mode AUDIO-BEST\n")
                self.assertTrue(read_until(b"audio best"))
                self.assertTrue(wait_config("mode", "audio-best"))

                send("https://example.com/slow.mp4\n")
                self.assertTrue(
                    read_until(
                        b"Started audio best download: "
                        b"https://example.com/slow.mp4"
                    )
                )
                time.sleep(0.2)
                send("\t")
                self.assertTrue(read_until(b"p play"))
                self.assertTrue(read_until(b"s stop"))
                send(" ")
                self.assertTrue(read_until(b"paused"), rendered()[-4000:])
                send(" ")
                time.sleep(0.2)
                send("a")
                time.sleep(0.2)
                send("a")
                time.sleep(0.2)
                send("d")
                send("\x1b")
                self.assertTrue(read_until(b"Removed:"), rendered()[-4000:])

                typo_target = temp_path / "Downloads"
                typo_target.mkdir()
                send(f"/output {temp_path / 'Downlaods'}")
                self.assertTrue(read_until(b"directory"))
                send("\t")
                time.sleep(0.1)
                send("\n")
                self.assertTrue(read_until(b"Download directory:"))

                output_dir = temp_path / "chosen-downloads"
                time.sleep(0.2)
                send(f"/output {output_dir}\n")
                self.assertTrue(
                    wait_config("download_dir", str(output_dir)),
                    f"config={read_config()!r}\n{rendered()[-4000:]}",
                )

                send("/help\n")
                self.assertTrue(read_until(b"dler command reference"))
                send("\x1b")
                time.sleep(0.3)
                send("/quit\n")
                process.wait(timeout=3)
                self.assertEqual(process.returncode, 0, rendered())
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=1)
                os.close(master)


if __name__ == "__main__":
    unittest.main()
