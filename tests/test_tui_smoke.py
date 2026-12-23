from __future__ import annotations

import curses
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
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch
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
    ESCAPE_DELAY_MS,
    QUALITY_ALIASES,
    SLASH_COMMANDS,
    DlerTUI,
    allocate_sections,
    content_bounds,
    display_width,
    fit_text,
    main_view_sections,
    palette_window,
    progress_segments,
    queue_row_selected,
    queue_window,
    summarize_error,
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

    def test_main_view_sections_split_by_status(self) -> None:
        tasks = [
            {"status": "completed"},
            {"status": "completed"},
            {"status": "downloading"},
            {"status": "queued"},
            {"status": "error"},
        ]
        active, queued, done = main_view_sections(tasks)
        self.assertEqual(active, [2])
        self.assertEqual(queued, [3])
        self.assertEqual(done, [0, 1, 4])

    def test_allocate_sections_keeps_each_section_visible(self) -> None:
        self.assertEqual(allocate_sections(3, 12, 25, 12), (3, 6, 3))
        self.assertEqual(allocate_sections(0, 5, 0, 9), (0, 5, 0))
        self.assertEqual(allocate_sections(3, 0, 37, 14), (3, 0, 11))
        self.assertEqual(allocate_sections(0, 0, 0, 20), (0, 0, 0))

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

    def test_mouse_events_do_not_replace_composer_with_history(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.composer = "/quality video-1080"
        interface.history = ["/help"]
        interface.history_index = 1
        interface._ui_dirty = False
        interface.log_visible = False
        with patch("dler.tui.curses.getmouse") as getmouse:
            interface._dispatch_key(curses.KEY_MOUSE)
        self.assertEqual(interface.composer, "/quality video-1080")
        self.assertEqual(interface.history_index, 1)
        getmouse.assert_called_once_with()

    def test_mouse_wheel_scrolls_newest_items_only(self) -> None:
        tasks = [
            {
                "id": str(index),
                "url": "https://example.com/video",
                "title": "video",
                "status": status,
                "progress": 0.0,
                "speed": None,
                "eta": None,
                "size": None,
                "error": None,
            }
            for index, status in enumerate(
                ["downloading", "pending", "pending", "pending"]
            )
        ]

        class Manager:
            def snapshot(self) -> list[dict]:
                return tasks

        interface = object.__new__(DlerTUI)
        interface.manager = Manager()
        interface.focus = "composer"
        interface.queue_follow = True
        interface.selected = 3
        interface.wheel_section = ""
        interface._scroll_queue(-1)
        self.assertEqual(interface.selected, 2)
        self.assertFalse(interface.queue_follow)
        interface._scroll_queue(-1)
        interface._scroll_queue(-1)
        self.assertEqual(interface.selected, 1)

    def test_mouse_wheel_targets_hovered_section(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.section_bounds = [
            ("ACTIVE", 2, 4),
            ("QUEUED", 5, 12),
            ("DONE", 13, 20),
        ]
        interface.wheel_section = ""
        interface._select_wheel_section(7)
        self.assertEqual(interface.wheel_section, "QUEUED")
        interface._select_wheel_section(15)
        self.assertEqual(interface.wheel_section, "DONE")
        interface._select_wheel_section(1)
        self.assertEqual(interface.wheel_section, "DONE")

    def test_done_section_selection_survives_redraw(self) -> None:
        class Screen:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 90)

            def addnstr(self, *args, **kwargs) -> None:
                pass

        tasks = [
            {
                "id": str(index),
                "url": "https://example.com/video",
                "title": f"item {index}",
                "status": status,
                "progress": 100.0 if status == "completed" else 0.0,
                "speed": "",
                "eta": "",
                "size": "10MiB",
                "error": "",
            }
            for index, status in enumerate(
                ["completed"] * 5 + ["queued"] * 3
            )
        ]

        class Manager:
            def snapshot(self) -> list[dict]:
                return tasks

        interface = object.__new__(DlerTUI)
        interface.screen = Screen()
        interface.colors = {}
        interface._origin_x = 0
        interface._content_width = 90
        interface.manager = Manager()
        interface.focus = "composer"
        interface.queue_follow = True
        interface.selected = 7
        interface.section_bounds = []
        interface.wheel_section = ""
        interface._draw_sections(tasks, 0, 24, 90)

        done_row = next(
            first
            for label, first, last in interface.section_bounds
            if label == "DONE"
        )
        interface._select_wheel_section(done_row + 1)
        interface._scroll_queue(-1)
        self.assertEqual(interface.selected, 3)
        interface._draw_sections(tasks, 0, 24, 90)
        self.assertEqual(interface.selected, 3)

    def test_up_and_down_navigate_multiple_slash_commands(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.composer = ""
        interface.composer_cursor = 0
        interface.history = ["/help", "/clear", "/quality video-1080"]
        interface.history_index = len(interface.history)
        interface.palette_index = 0
        interface.palette_navigated = False

        interface._handle_composer_key(curses.KEY_UP)
        self.assertEqual(interface.composer, "/quality video-1080")
        interface._handle_composer_key(curses.KEY_UP)
        self.assertEqual(interface.composer, "/clear")
        interface._handle_composer_key(curses.KEY_UP)
        self.assertEqual(interface.composer, "/help")

        interface._handle_composer_key(curses.KEY_DOWN)
        self.assertEqual(interface.composer, "/clear")
        interface._handle_composer_key(curses.KEY_DOWN)
        self.assertEqual(interface.composer, "/quality video-1080")

    def test_editing_after_history_returns_arrows_to_command_palettes(
        self,
    ) -> None:
        for prefix in ("!", "/"):
            with self.subTest(prefix=prefix):
                interface = object.__new__(DlerTUI)
                interface.composer = ""
                interface.composer_cursor = 0
                interface.history = ["/help", "/clear"]
                interface.history_index = len(interface.history)
                interface.palette_index = 0
                interface.palette_navigated = False

                interface._handle_composer_key(curses.KEY_UP)
                self.assertEqual(interface.composer, "/clear")

                interface._handle_composer_key("\x15")
                interface._handle_composer_key(prefix)
                self.assertEqual(interface.composer, prefix)

                interface._handle_composer_key(curses.KEY_DOWN)
                self.assertEqual(interface.composer, prefix)
                self.assertEqual(interface.palette_index, 1)
                self.assertTrue(interface.palette_navigated)


class DisplayLayoutTests(unittest.TestCase):
    def test_error_summary_uses_root_error_line(self) -> None:
        message = (
            "[BiliBili] Extracting URL: https://example.com/video\n"
            "WARNING: unable to decrypt cookies\n"
            "ERROR: [BiliBili] Unable to download webpage: HTTP Error 412"
        )
        self.assertEqual(
            summarize_error(message),
            "[BiliBili] HTTP Error 412",
        )

    def test_log_keeps_full_error_and_scrolls_older(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.messages = deque(maxlen=30)
        interface.log_scroll = 0
        interface._log(
            "first-visible-line\nERROR: final-root-cause",
            "error",
        )
        self.assertIn("\n", interface.messages[-1][0])
        interface._handle_log_key(curses.KEY_UP)
        self.assertEqual(interface.log_scroll, 1)
        interface._handle_log_key(curses.KEY_END)
        self.assertEqual(interface.log_scroll, 0)
        interface._handle_log_key("q")
        self.assertFalse(interface.log_visible)

    def test_terminal_uses_short_escape_delay(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.screen = Mock()
        interface._mouse_enabled = False
        interface._ui_dirty = False
        with (
            patch("dler.tui.curses.raw"),
            patch("dler.tui.curses.noecho"),
            patch("dler.tui.curses.set_escdelay") as set_escape_delay,
            patch("dler.tui.curses.mousemask", return_value=(0, 0)),
            patch("dler.tui.curses.mouseinterval"),
            patch("dler.tui.curses.has_colors", return_value=False),
            patch("dler.tui.curses.curs_set"),
        ):
            interface._setup_terminal()
        set_escape_delay.assert_called_once_with(ESCAPE_DELAY_MS)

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
                "/resume",
                "/quality",
                "/queue",
                "/clear",
                "/doctor",
                "/log",
                "/help",
                "/quit",
            ],
        )

    def test_resume_command_opens_session_picker(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.manager = Mock()
        interface.manager.session_id = "current"
        interface.sessions_visible = False
        interface.sessions = []
        interface.session_index = 4
        interface._log = lambda *args, **kwargs: None
        session = {"id": "previous", "created_at": time.time(), "tasks": []}
        with patch(
            "dler.tui.list_sessions", return_value=[session]
        ) as listing:
            interface._run_slash_command("/resume")
        listing.assert_called_once_with(exclude_id="current")
        self.assertTrue(interface.sessions_visible)
        self.assertEqual(interface.sessions, [session])
        self.assertEqual(interface.session_index, 0)

    def test_resume_session_restores_selected_session(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.manager = Mock()
        interface.manager.restore_session.return_value = (2, 1, 0)
        interface.manager.snapshot.return_value = [{"id": "a"}, {"id": "b"}]
        interface.sessions_visible = True
        interface.selected = 0
        interface.queue_follow = False
        interface._log = lambda *args, **kwargs: None
        interface._resume_session(
            {"id": "previous", "created_at": time.time(), "tasks": []}
        )
        self.assertFalse(interface.sessions_visible)
        interface.manager.restore_session.assert_called_once_with([])
        self.assertEqual(interface.selected, 1)
        self.assertTrue(interface.queue_follow)

    def test_command_palette_scrolls_to_log(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.composer = "/"
        interface.composer_cursor = 1
        interface.history = []
        interface.history_index = 0
        interface.palette_index = 0
        interface.palette_navigated = False
        for _ in range(list(SLASH_COMMANDS).index("/log")):
            interface._handle_composer_key(curses.KEY_DOWN)
        entries = interface._palette_entries()
        self.assertEqual(entries[interface.palette_index][0], "/log")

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
        interface.custom_format = ""
        interface.url = ""
        interface._log = lambda text, style="info": None
        interface._rebuild_managed_ytdlp_args = lambda: None
        with patch("dler.tui.save_config") as save:
            interface._configure_quality("1080p")
        self.assertEqual(interface.download_mode, "video-1080")
        save.assert_called_once_with({"mode": "video-1080", "format": ""})

    def test_setup_editor_contains_only_raw_ytdlp_args(self) -> None:
        interface = object.__new__(DlerTUI)
        synced = interface._sync_setup_editor_content(
            "# old template comment\n"
            "--limit-rate 5M\n"
            "--proxy http://127.0.0.1:7890\n"
        )
        self.assertEqual(
            synced,
            "# old template comment\n"
            "--limit-rate 5M\n--proxy http://127.0.0.1:7890\n",
        )
        self.assertEqual(interface._sync_setup_editor_content(synced), synced)

    def test_setup_raw_editor_updates_next_download_args(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.editor_kind = "setup"
        interface.editor_path = Path("/tmp/yt-dlp.args")
        interface.editor_lines = [
            "# comment",
            "--limit-rate 5M",
            "--proxy http://127.0.0.1:7890",
        ]
        interface.editor_dirty = True
        interface.editor_exit_armed = False
        interface.editor_status = ""
        interface.extra_ytdlp_args = []
        interface.manager = Mock()
        interface._ui_dirty = False
        interface._log = lambda text, style="info": None
        with patch("dler.tui.atomic_write_text") as write:
            interface._save_editor()
        self.assertEqual(
            interface.extra_ytdlp_args,
            [
                "--limit-rate",
                "5M",
                "--proxy",
                "http://127.0.0.1:7890",
            ],
        )
        self.assertTrue(interface._ui_dirty)
        interface.manager.set_extra_ytdlp_args.assert_called_once_with(
            interface.extra_ytdlp_args
        )
        write.assert_called_once_with(
            Path("/tmp/yt-dlp.args"),
            "# comment\n--limit-rate 5M\n--proxy http://127.0.0.1:7890\n",
            private=True,
        )

    def test_editor_single_line_paste_does_not_duplicate(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.editor_lines = ["# Netscape HTTP Cookie File"]
        interface.editor_row = 0
        interface.editor_col = 0
        interface.editor_dirty = False
        interface.editor_exit_armed = True
        interface._editor_paste(".example.com\tTRUE\t/\tsession\tabc")
        self.assertEqual(
            interface.editor_lines,
            [".example.com\tTRUE\t/\tsession\tabc# Netscape HTTP Cookie File"],
        )
        self.assertEqual(interface.editor_row, 0)

    def test_editor_multi_line_paste(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.editor_lines = ["ab"]
        interface.editor_row = 0
        interface.editor_col = 1
        interface.editor_dirty = False
        interface.editor_exit_armed = False
        interface._editor_paste("x\ny")
        self.assertEqual(interface.editor_lines, ["ax", "yb"])
        self.assertEqual((interface.editor_row, interface.editor_col), (1, 1))

    def test_setup_save_clamps_cursor_when_content_shrinks(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.editor_kind = "setup"
        interface.editor_path = Path("/tmp/yt-dlp.args")
        interface.editor_lines = ["--limit-rate 5M", "", ""]
        interface.editor_row = 2
        interface.editor_col = 0
        interface.editor_dirty = True
        interface.editor_exit_armed = False
        interface.editor_status = ""
        interface.extra_ytdlp_args = []
        interface.manager = Mock()
        interface._ui_dirty = False
        interface._log = lambda text, style="info": None
        with patch("dler.tui.atomic_write_text"):
            interface._save_editor()
        self.assertEqual(interface.editor_lines, ["--limit-rate 5M"])
        self.assertEqual(interface.editor_row, 0)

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

    def test_top_bar_keeps_original_context_layout(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.writes: list[tuple[int, int, str]] = []

            def getmaxyx(self) -> tuple[int, int]:
                return 24, 240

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
        interface._origin_x = 0
        interface._content_width = 200
        interface.colors = {}
        interface.context_url = "https://example.com/video"
        interface.cookie_path = None
        interface.browser_cookie = "firefox"
        interface.output_dir = Path("/tmp/output")
        interface._draw_context(200)
        preview = " ".join(text for _, _, text in screen.writes)
        self.assertIn("URL", preview)
        self.assertIn("https://example.com/video", preview)
        self.assertIn("Cookie", preview)
        self.assertIn("auto · firefox browser", preview)
        self.assertIn("Output", preview)
        self.assertIn("/tmp/output", preview)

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

    def test_setup_editor_refreshes_shared_cli_settings(self) -> None:
        interface = object.__new__(DlerTUI)
        interface.download_mode = "video-best"
        interface.output_dir = Path("/tmp/old")
        interface.cookie_path = None
        interface.browser_cookie = None
        interface.extra_ytdlp_args = []
        interface.manager = Mock()
        interface._log = lambda text, style="info": None
        config = {
            "mode": "audio-high",
            "download_dir": "/tmp/new",
            "cookie": "",
            "browser": "google-chrome",
        }
        with (
            patch("dler.tui.load_config", return_value=config),
            patch("dler.tui.resolve_output_dir", return_value=Path("/tmp/new")),
            patch("dler.tui.resolve_cookie", return_value=None),
            patch("dler.tui.detect_default_browser", return_value="chrome"),
            patch(
                "dler.tui.read_ytdlp_args",
                return_value=["--proxy", "http://127.0.0.1:7890"],
            ),
        ):
            interface._refresh_setup_state()

        self.assertEqual(interface.download_mode, "audio-high")
        self.assertEqual(interface.output_dir, Path("/tmp/new"))
        self.assertEqual(interface.browser_cookie, "chrome")
        self.assertEqual(
            interface.extra_ytdlp_args,
            ["--proxy", "http://127.0.0.1:7890"],
        )
        interface.manager.set_browser_cookie.assert_called_once_with("chrome")
        interface.manager.set_extra_ytdlp_args.assert_called_once_with(
            ["--proxy", "http://127.0.0.1:7890"]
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
                    "XDG_STATE_HOME": str(temp_path / "state"),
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
                setup_path = temp_path / "config" / "dler" / "yt-dlp.args"
                setup_args = setup_path.read_text(encoding="utf-8")
                self.assertIn("--format ba/b", setup_args)
                self.assertIn("--extract-audio", setup_args)
                send("https://example.com/audio.mp3\n")
                self.assertTrue(
                    read_until(
                        b"Started audio best download: "
                        b"https://example.com/audio.mp3"
                    )
                )
                self.assertTrue(read_until(b"TUI test video"))
                self.assertTrue(read_until(b"Completed: TUI test video"))
                self.assertIn("DONE · 1", rendered())
                self.assertIn("✓ TUI test video", rendered())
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

                setup_path.write_text(
                    "--limit-rate 5M\n",
                    encoding="utf-8",
                )
                send("!setup\n")
                self.assertTrue(read_until(b"YT-DLP ARGUMENTS"))
                self.assertTrue(read_until(b"--limit-rate 5M"))
                send("\x13")
                self.assertTrue(
                    read_until(b"13 arguments"),
                    rendered()[-4000:],
                )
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
                self.assertIn(
                    "--limit-rate 5M",
                    setup_path.read_text(encoding="utf-8"),
                )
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
