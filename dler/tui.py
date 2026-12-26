from __future__ import annotations

import curses
import json
import locale
import os
import queue
import re
import select
import shlex
import shutil
import subprocess
import sys
import termios
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Any

from . import __version__
from .core import (
    DEFAULT_MODE,
    DlerError,
    DownloadManager,
    MediaInfo,
    MODES,
    atomic_write_text,
    complete_path,
    cookie_summary,
    default_cookie_path,
    detect_default_browser,
    doctor_checks,
    ensure_ytdlp_config,
    fetch_info,
    format_ytdlp_args,
    inspect_cookie_text,
    list_sessions,
    load_config,
    normalize_url,
    parse_ytdlp_args_text,
    path_suggestions,
    prepare_cookie_file,
    read_url_file,
    read_ytdlp_args,
    resolve_cookie,
    resolve_mode,
    resolve_output_dir,
    save_config,
    session_task_counts,
    sessions_dir,
    shorten_url,
    ytdlp_config_path,
)
from .theme import (
    Rgb,
    basic_curses_color,
    nearest_xterm_color,
    palette_for_background,
    parse_osc_background,
    parse_hex_color,
    terminal_background,
)


SLASH_COMMANDS = {
    "/url": "download URL using the configured quality",
    "/cookie": "set cookie file path or clear",
    "/output": "set download directory",
    "/import": "import multiple URLs from a text file",
    "/resume": "pick a past session and resume its downloads",
    "/quality": "set download quality",
    "/queue": "select downloads; p play · s stop · d delete · r retry",
    "/clear": "clear finished queue items",
    "/doctor": "check dependencies and paths",
    "/log": "view the complete current-session log",
    "/help": "show command help",
    "/quit": "quit dler",
}

BANG_COMMANDS = {
    "!cookie": "open the Cookie text editor",
    "!setup": "edit the yt-dlp arguments used by the CLI and TUI",
}

COMMANDS_WITH_ARGUMENTS = {
    "/url",
    "/cookie",
    "/output",
    "/import",
    "/mode",
    "/quality",
}

PATH_COMMANDS = {"/cookie", "/output", "/import"}
CHOICE_COMMANDS = {"/mode", "/quality"}
HIDDEN_COMMANDS = {"/mode", "/h", "/q"}
QUALITY_ALIASES = {
    "best": "video-best",
    "highest": "video-best",
    "1080": "video-1080",
    "1080p": "video-1080",
    "720": "video-720",
    "720p": "video-720",
    "audio": "audio-best",
    "audio-best": "audio-best",
    "audio-high": "audio-high",
    "auto": "auto",
}
CONTENT_MAX_WIDTH = 110
MIN_UI_WIDTH = 60
MIN_UI_HEIGHT = 20
ESCAPE_DELAY_MS = 25
URL_IN_TEXT_RE = re.compile(r"https?://[^\s)]+")


def session_label(session: dict[str, Any]) -> str:
    created = session.get("created_at")
    if isinstance(created, (int, float)):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(created))
    return str(session.get("id") or "session")


def cell_width(character: str) -> int:
    """Return terminal cell width without introducing a wcwidth dependency."""
    if not character:
        return 0
    if unicodedata.combining(character) or unicodedata.category(character) in {
        "Cc",
        "Cf",
        "Mn",
        "Me",
    }:
        return 0
    return 2 if unicodedata.east_asian_width(character) in {"W", "F"} else 1


def display_width(text: str) -> int:
    return sum(cell_width(character) for character in text)


def slice_cells(text: str, width: int, *, tail: bool = False) -> str:
    """Take at most ``width`` cells from the start or end of ``text``."""
    if width <= 0:
        return ""
    selected: list[str] = []
    used = 0
    source = reversed(text) if tail else text
    for character in source:
        character_width = cell_width(character)
        if used + character_width > width:
            break
        selected.append(character)
        used += character_width
    if tail:
        selected.reverse()
    return "".join(selected)


def fit_text(text: str, width: int, *, tail: bool = False) -> str:
    """Clip text to a cell width, adding an ellipsis when needed."""
    if width <= 0:
        return ""
    if display_width(text) <= width:
        return text
    if width == 1:
        return "…"
    return slice_cells(text, width - 1, tail=tail) + "…"


def wrap_text(text: str, width: int) -> list[str]:
    """Wrap display-width-aware while preserving words where possible."""
    width = max(1, width)
    if not text:
        return [""]
    lines: list[str] = []
    remaining = text
    while remaining:
        if display_width(remaining) <= width:
            lines.append(remaining)
            break
        line = slice_cells(remaining, width)
        if not line:
            lines.append("…")
            break
        if len(line) < len(remaining):
            split = line.rfind(" ")
            if split >= max(1, len(line) // 2):
                line = line[:split]
        lines.append(line)
        remaining = remaining[len(line) :].lstrip()
    return lines or [""]


def summarize_error(text: str) -> str:
    """Return one actionable line while preserving the full error in /log."""
    lines = [
        " ".join(line.split())
        for line in str(text).splitlines()
        if line.strip()
    ]
    if not lines:
        return "download failed"
    for line in reversed(lines):
        if "error" in line.lower():
            clean = line.removeprefix("ERROR: ").strip()
            extractor = re.search(r"\[[^\]]+\]", clean)
            http_error = re.search(
                r"HTTP Error\s+\d+(?::\s*[^()]+)?",
                clean,
            )
            if http_error:
                message = http_error.group(0).strip()
                return (
                    f"{extractor.group(0)} {message}"
                    if extractor
                    else message
                )
            return shorten_url(clean, 88)
    clean = lines[-1].removeprefix("ERROR: ").strip()
    return shorten_url(clean, 88)


def content_bounds(terminal_width: int) -> tuple[int, int]:
    column_width = min(max(1, terminal_width), CONTENT_MAX_WIDTH)
    return (terminal_width - column_width) // 2, column_width


def progress_segments(progress: float, width: int) -> tuple[str, str]:
    """Return completed and remaining progress-bar glyphs."""
    width = max(1, width)
    progress = max(0.0, min(100.0, progress))
    done_cells = round(width * progress / 100)
    if done_cells >= width:
        return "━" * width, ""
    if done_cells <= 0:
        return "", "─" * width
    return "━" * (done_cells - 1) + "╸", "─" * (width - done_cells)


ACTIVE_QUEUE_STATUSES = frozenset(
    {"starting", "downloading", "paused", "cancelling"}
)
FINISHED_QUEUE_STATUSES = frozenset({"completed", "cancelled", "error"})


def main_view_sections(
    tasks: list[dict[str, Any]],
) -> tuple[list[int], list[int], list[int]]:
    """Return active, queued, and finished index lists."""
    active: list[int] = []
    queued: list[int] = []
    done: list[int] = []
    for index, task in enumerate(tasks):
        status = task["status"]
        if status in ACTIVE_QUEUE_STATUSES:
            active.append(index)
        elif status in FINISHED_QUEUE_STATUSES:
            done.append(index)
        else:
            queued.append(index)
    return active, queued, done


def allocate_sections(
    active: int,
    queued: int,
    done: int,
    item_rows: int,
) -> tuple[int, int, int]:
    """Split item capacity between sections, keeping ACTIVE fully visible."""
    counts = [active, queued, done]
    nonempty = [index for index, count in enumerate(counts) if count > 0]
    alloc = [0, 0, 0]
    if not nonempty or item_rows <= 0:
        return (0, 0, 0)
    item_rows = min(item_rows, sum(counts))
    for index in (0, 1, 2):
        if index in nonempty and item_rows > 0:
            alloc[index] = 1
            item_rows -= 1
    spare = min(active - alloc[0], item_rows)
    alloc[0] += spare
    item_rows -= spare
    done_target = max(1, (sum(alloc) + item_rows) // 4)
    spare = min(done - alloc[2], max(0, done_target - alloc[2]), item_rows)
    alloc[2] += spare
    item_rows -= spare
    spare = min(queued - alloc[1], item_rows)
    alloc[1] += spare
    item_rows -= spare
    spare = min(done - alloc[2], item_rows)
    alloc[2] += spare
    item_rows -= spare
    for index in (1, 0):
        spare = min(counts[index] - alloc[index], item_rows)
        alloc[index] += spare
        item_rows -= spare
    return (alloc[0], alloc[1], alloc[2])


def queue_window(
    tasks: list[dict[str, Any]],
    selected: int,
    visible_count: int,
    follow: bool,
) -> tuple[int, int]:
    """Return the visible queue start and selected index."""
    visible_count = max(1, visible_count)
    if not tasks:
        return 0, 0
    if follow:
        follow_index = next(
            (
                index
                for index, task in enumerate(tasks)
                if task["status"] in {"starting", "downloading", "paused"}
            ),
            None,
        )
        if follow_index is not None:
            return (
                min(follow_index, max(0, len(tasks) - visible_count)),
                follow_index,
            )
        selected = len(tasks) - 1
    selected = max(0, min(selected, len(tasks) - 1))
    start = max(
        0,
        min(selected - visible_count + 1, len(tasks) - visible_count),
    )
    return start, selected


def queue_row_selected(
    queue_mode: bool,
    index: int,
    selected: int,
) -> bool:
    return queue_mode and index == selected


def palette_window(
    total: int,
    selected: int,
    max_visible: int = 10,
) -> tuple[int, int]:
    """Return a fixed-height browser window for palette entries."""
    total = max(0, total)
    if total == 0:
        return 0, 0
    visible = min(total, max(1, max_visible))
    selected = max(0, min(selected, total - 1))
    start = max(
        0,
        min(selected - visible + 1, total - visible),
    )
    return start, visible


class DlerTUI:
    def __init__(
        self,
        screen: curses.window,
        *,
        initial_url: str = "",
        cookie_path: str | None = None,
        output_dir: Path,
        browser_cookie: str | None = None,
        terminal_background_rgb: Rgb | None = None,
        startup_messages: list[str] | None = None,
    ) -> None:
        self.screen = screen
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.url = initial_url.strip()
        self.context_url = ""
        self.context_urls: set[str] = set()
        self.context_seen_tasks = False
        self.info: MediaInfo | None = None
        self.cookie_path = cookie_path
        self.browser_cookie = browser_cookie
        self.terminal_background_rgb = (
            terminal_background_rgb or terminal_background()
        )
        self.palette = palette_for_background(self.terminal_background_rgb)
        self.output_dir = output_dir
        self.mode = "main"
        self.focus = "composer"
        self.composer = ""
        self.composer_cursor = 0
        self.history: list[str] = []
        self.history_index = 0
        self.palette_index = 0
        self.palette_navigated = False
        self.messages: deque[tuple[str, str]] = deque(maxlen=30)
        self.quit_armed = False
        self.running = True
        self.selected = 0
        self.queue_follow = True
        self.spinner_index = 0
        self.help_visible = False
        self.log_visible = False
        self.log_scroll = 0
        self.sessions_visible = False
        self.sessions: list[dict[str, Any]] = []
        self.session_index = 0
        self.section_bounds: list[tuple[str, int, int]] = []
        self.wheel_section = ""
        self.seen_statuses: dict[str, str] = {}
        self.colors: dict[str, int] = {}
        self.config = load_config()
        self.download_mode = str(
            self.config.get("mode") or DEFAULT_MODE
        ).strip().lower()
        if self.download_mode not in MODES:
            self.download_mode = DEFAULT_MODE
        self.custom_format = str(self.config.get("format") or "").strip()
        self.truecolor = False
        self._origin_x = 0
        self._content_width = 0
        self._mouse_enabled = False
        self._ui_dirty = True
        self._screen_size = (0, 0)
        self._spinner_value: int | None = None
        self._task_signature: tuple[Any, ...] = ()

        try:
            self.extra_ytdlp_args = read_ytdlp_args()
        except DlerError as error:
            self.extra_ytdlp_args = []
            startup_messages = [*(startup_messages or []), f"Setup error: {error}"]

        self.manager = DownloadManager(
            output_dir=self.output_dir,
            cookie_path=self.cookie_path,
            browser_cookie=self.browser_cookie,
            extra_ytdlp_args=self.extra_ytdlp_args,
            on_change=lambda: self.events.put(("refresh", None)),
            session_dir=sessions_dir(),
            resolve_titles=True,
        )
        self._ensure_ytdlp_args_file()

        self.editor_kind = ""
        self.editor_path = Path()
        self.editor_lines: list[str] = [""]
        self.editor_row = 0
        self.editor_col = 0
        self.editor_scroll = 0
        self.editor_dirty = False
        self.editor_exit_armed = False
        self.editor_status = ""
        self.editor_cookie_json = False

        for message in startup_messages or []:
            self._log(message, "error")

    def run(self) -> int:
        locale.setlocale(locale.LC_ALL, "")
        self._setup_terminal()
        if self.url:
            self._start_download(self.url)
        self._log_cookie_source()
        self._log("Ready. Type a URL or /help. Use !cookie and !setup for editors.")

        while self.running:
            while True:
                try:
                    event, payload = self.events.get_nowait()
                except queue.Empty:
                    break
                if event == "metadata":
                    task_url, payload = payload
                    if isinstance(payload, MediaInfo):
                        self.info = payload
                        self.manager.update_title(
                            str(task_url), payload.title, payload.size
                        )
                    else:
                        self._log(str(payload), "error")
                    self._ui_dirty = True
                elif event == "refresh":
                    self._ui_dirty = True
                elif event == "task_title":
                    task_url, title, size = payload
                    self.manager.update_title(
                        str(task_url), str(title), str(size)
                    )
                    self._ui_dirty = True
            self._poll_tasks()
            delay = 0.12 if self.manager.active_count() else 0.25
            try:
                readable = select.select([sys.stdin.fileno()], [], [], delay)[0]
            except (OSError, ValueError):
                readable = []
            if readable:
                while self.running and self._handle_key():
                    pass
                self._ui_dirty = True
            self._render()

        self.manager.close()
        curses.curs_set(1)
        return 0

    def _setup_terminal(self) -> None:
        curses.raw()
        curses.noecho()
        self.screen.keypad(True)
        self.screen.timeout(0)
        if hasattr(curses, "set_escdelay"):
            curses.set_escdelay(ESCAPE_DELAY_MS)
        if all(
            hasattr(curses, name)
            for name in ("mousemask", "mouseinterval", "ALL_MOUSE_EVENTS")
        ):
            try:
                curses.mousemask(curses.ALL_MOUSE_EVENTS)
                curses.mouseinterval(0)
                self._mouse_enabled = True
            except curses.error:
                self._mouse_enabled = False
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        if curses.has_colors():
            curses.start_color()
            try:
                curses.use_default_colors()
            except curses.error:
                pass
            colorterm = os.environ.get("COLORTERM", "").lower()
            self.truecolor = (
                "NO_COLOR" not in os.environ
                and colorterm in {"truecolor", "24bit"}
                and curses.COLORS >= 256
                and curses.COLOR_PAIRS >= 32
                and curses.can_change_color()
                and (
                    hasattr(curses, "init_extended_color")
                    or hasattr(curses, "init_color")
                )
            )
            self._init_colors()
        self._ui_dirty = True

    def _init_colors(self) -> None:
        active_palette = self.palette
        roles = tuple(active_palette)
        color_ids: dict[str, int] = {}
        for offset, role in enumerate(roles):
            red, green, blue = active_palette[role]
            if self.truecolor:
                color_index = 16 + offset
                try:
                    if hasattr(curses, "init_extended_color"):
                        curses.init_extended_color(
                            color_index,
                            red * 1000 // 255,
                            green * 1000 // 255,
                            blue * 1000 // 255,
                        )
                    else:
                        curses.init_color(
                            color_index,
                            red * 1000 // 255,
                            green * 1000 // 255,
                            blue * 1000 // 255,
                        )
                except curses.error:
                    self.truecolor = False
                    color_ids.clear()
                    break
                color_ids[role] = color_index
            elif curses.COLORS >= 256:
                color_ids[role] = nearest_xterm_color((red, green, blue))
            else:
                color_ids[role] = basic_curses_color((red, green, blue))
        if not self.truecolor:
            color_ids = {
                role: (
                    nearest_xterm_color(rgb)
                    if curses.COLORS >= 256
                    else basic_curses_color(rgb)
                )
                for role, rgb in active_palette.items()
            }

        try:
            default_background = -1
            curses.init_pair(31, color_ids["text"], default_background)
        except curses.error:
            default_background = curses.COLOR_BLACK

        def pair(
            index: int,
            foreground: str,
            background: str | None = None,
        ) -> int:
            curses.init_pair(
                index,
                color_ids[foreground],
                (
                    default_background
                    if background is None
                    else color_ids[background]
                ),
            )
            return curses.color_pair(index)

        self.colors = {
            "accent": pair(1, "accent"),
            "info": pair(2, "text"),
            "success": pair(3, "success"),
            "warning": pair(4, "dim"),
            "error": pair(5, "error"),
            "text": pair(6, "text"),
            "command": pair(7, "accent"),
            "muted": pair(8, "dim"),
            "dim": pair(9, "dim"),
            "rule": pair(10, "rule"),
            "surface": pair(11, "text"),
            "header": pair(12, "text"),
            "chip_url": pair(13, "dim"),
            "chip_command": pair(14, "dim"),
            "chip_action": pair(15, "dim"),
            "surface_accent": pair(16, "accent"),
            "selection": pair(17, "selection_text", "selection_list"),
            "selection_queue": pair(18, "selection_text", "selection_queue"),
            "selection_accent": pair(19, "selection_accent", "selection_list"),
            "selection_queue_accent": pair(
                20, "selection_accent", "selection_queue"
            ),
            "selection_dim": pair(21, "selection_dim", "selection_list"),
            "selection_queue_dim": pair(
                22, "selection_dim", "selection_queue"
            ),
            "progress_todo": pair(23, "progress_todo"),
            "background": pair(24, "text"),
            "error_selection": pair(
                25, "selection_error", "selection_list"
            ),
            "error_queue_selection": pair(
                26, "selection_error", "selection_queue"
            ),
            "success_selection": pair(
                27, "selection_success", "selection_list"
            ),
            "success_queue_selection": pair(
                28, "selection_success", "selection_queue"
            ),
            "progress_todo_selection": pair(
                29, "selection_progress_todo", "selection_list"
            ),
            "progress_todo_queue": pair(
                30, "selection_progress_todo", "selection_queue"
            ),
        }

    def _handle_key(self) -> bool:
        try:
            key = self.screen.get_wch()
        except curses.error:
            return False
        self._dispatch_key(key)
        return True

    def _dispatch_key(self, key: int | str) -> None:
        self._ui_dirty = True
        if key == curses.KEY_MOUSE:
            try:
                mouse = curses.getmouse()
            except curses.error:
                return
            button_state = int(mouse[4])
            if self.log_visible:
                if button_state & getattr(curses, "BUTTON4_PRESSED", 0):
                    self.log_scroll += 3
                elif button_state & getattr(curses, "BUTTON5_PRESSED", 0):
                    self.log_scroll = max(0, self.log_scroll - 3)
            elif not getattr(self, "help_visible", False) and not getattr(
                self, "sessions_visible", False
            ):
                if button_state & getattr(curses, "BUTTON4_PRESSED", 0):
                    self._select_wheel_section(int(mouse[2]))
                    self._scroll_queue(-1)
                elif button_state & getattr(curses, "BUTTON5_PRESSED", 0):
                    self._select_wheel_section(int(mouse[2]))
                    self._scroll_queue(1)
            return
        if key == curses.KEY_RESIZE:
            self._sync_terminal_size()
            return
        if self.sessions_visible:
            self._handle_sessions_key(key)
            return
        if self.help_visible:
            self.help_visible = False
            return
        if self.log_visible:
            self._handle_log_key(key)
            return
        if self.mode == "editor":
            self._handle_editor_key(key)
        elif self.focus == "queue":
            self._handle_queue_key(key)
        else:
            self._handle_composer_key(key)

    def _select_wheel_section(self, y: int) -> None:
        for label, first, last in getattr(self, "section_bounds", []):
            if first <= y <= last:
                self.wheel_section = label
                return

    def _scroll_queue(self, delta: int) -> None:
        tasks = self.manager.snapshot()
        if not tasks:
            return
        if self.focus == "queue":
            indices = list(range(len(tasks)))
        else:
            active, queued, done = main_view_sections(tasks)
            sections = {
                "ACTIVE": active,
                "QUEUED": queued,
                "DONE": done,
            }
            indices = (
                sections.get(self.wheel_section)
                or queued
                or active
                or done
            )
        if not indices:
            return
        self.queue_follow = False
        position = (
            indices.index(self.selected)
            if self.selected in indices
            else len(indices) - 1
        )
        position = max(0, min(len(indices) - 1, position + delta))
        self.selected = indices[position]

    def _handle_queue_key(self, key: int | str) -> None:
        if key in {"\x11", "\x03"}:
            self._request_quit()
            return
        if key in {"\x1b", "\t", "q"}:
            self._set_focus("composer")
            return
        tasks = self.manager.snapshot()
        if key in {curses.KEY_UP, "k"}:
            if tasks:
                self.queue_follow = False
                self.selected = max(0, self.selected - 1)
            return
        if key in {curses.KEY_DOWN, "j"}:
            if tasks:
                self.queue_follow = False
                self.selected = min(len(tasks) - 1, self.selected + 1)
            return
        if not tasks:
            return
        self.selected = min(self.selected, len(tasks) - 1)
        task = tasks[self.selected]
        task_id = str(task["id"])
        if key in {"s", "c"}:
            if self.manager.cancel(task_id):
                self._log(f"Stopped: {task['title']}", "warning")
        elif key == " ":
            if task["status"] == "paused":
                if self.manager.resume(task_id):
                    self._log(f"Resumed: {task['title']}", "success")
            elif self.manager.pause(task_id):
                self._log(f"Paused: {task['title']}", "warning")
            else:
                self._log(
                    f"Cannot pause {task['status']} item: {task['title']}",
                    "warning",
                )
        elif key == "p":
            self._play(str(task["url"]))
        elif key == "a":
            count = self.manager.pause_all()
            if count:
                self._log(f"Paused {count} item(s)", "warning")
            else:
                count = self.manager.resume_all()
                if count:
                    self._log(f"Resumed {count} item(s)", "success")
                else:
                    self._log("No pausable queue items")
        elif key == "r":
            if self.manager.retry(task_id):
                self._log(f"Retrying: {task['title']}", "success")
            else:
                self._log("Only failed or cancelled items can be retried", "warning")
        elif key in {"d", "x"}:
            # TODO: The delete confirmation flow is intentionally undecided.
            if self.manager.remove(task_id):
                self._log(f"Removed: {task['title']}")
                if self.selected >= len(self.manager.snapshot()):
                    self.selected = max(0, len(self.manager.snapshot()) - 1)
        elif key in {"\n", "\r"}:
            count = self.manager.start_all()
            self._log(f"Started {count} pending download(s)")

    def _handle_log_key(self, key: int | str) -> None:
        if key in {"\x1b", "\t", "q"}:
            self.log_visible = False
        elif key in {curses.KEY_UP, "k"}:
            self.log_scroll += 1
        elif key in {curses.KEY_DOWN, "j"}:
            self.log_scroll = max(0, self.log_scroll - 1)
        elif key == curses.KEY_PPAGE:
            self.log_scroll += 10
        elif key == curses.KEY_NPAGE:
            self.log_scroll = max(0, self.log_scroll - 10)
        elif key == curses.KEY_HOME:
            self.log_scroll = 10**9
        elif key == curses.KEY_END:
            self.log_scroll = 0

    def _set_focus(self, focus: str) -> None:
        if focus != "queue":
            self.queue_follow = True
        elif self.queue_follow:
            self.selected = queue_window(
                self.manager.snapshot(),
                self.selected,
                1,
                True,
            )[1]
        self.focus = focus
        try:
            curses.curs_set(1 if focus == "composer" else 0)
        except curses.error:
            pass

    def _handle_composer_key(self, key: int | str) -> None:
        if key in {"\n", "\r"}:
            if not self._accept_palette(execute_exact=True):
                self._submit_prompt(self.composer)
            return
        if key in {"\x11", "\x03"}:
            self._request_quit()
            return
        if key == "\x1b":
            self.composer = ""
            self.composer_cursor = 0
            self._leave_history()
            self._reset_palette()
            return
        if key == "\x16":
            self._insert_composer(self._paste_clipboard())
            return
        if key == "\x15":
            self.composer = ""
            self.composer_cursor = 0
            self._leave_history()
            self._reset_palette()
            return
        if key == "\x17":
            before = self.composer[: self.composer_cursor].rstrip()
            cut = before.rfind(" ") + 1
            self.composer = before[:cut] + self.composer[self.composer_cursor :]
            self.composer_cursor = cut
            self._leave_history()
            self._reset_palette()
            return
        if key == "\t":
            if not self.composer.strip():
                self._set_focus("queue")
                return
            if not self._accept_palette(execute_exact=False):
                self._complete_composer()
            return
        if key in {curses.KEY_LEFT}:
            self.composer_cursor = max(0, self.composer_cursor - 1)
            return
        if key in {curses.KEY_RIGHT}:
            self.composer_cursor = min(len(self.composer), self.composer_cursor + 1)
            return
        if key in {curses.KEY_HOME}:
            self.composer_cursor = 0
            return
        if key in {curses.KEY_END}:
            self.composer_cursor = len(self.composer)
            return
        if key in {curses.KEY_UP}:
            browsing_history = self.history_index < len(self.history)
            entries = [] if browsing_history else self._palette_entries()
            if entries:
                self.palette_index = max(0, self.palette_index - 1)
                self.palette_navigated = True
            elif self.history:
                self.history_index = max(0, self.history_index - 1)
                self.composer = self.history[self.history_index]
                self.composer_cursor = len(self.composer)
            return
        if key in {curses.KEY_DOWN}:
            browsing_history = self.history_index < len(self.history)
            entries = [] if browsing_history else self._palette_entries()
            if entries:
                self.palette_index = min(len(entries) - 1, self.palette_index + 1)
                self.palette_navigated = True
            elif self.history:
                self.history_index = min(len(self.history), self.history_index + 1)
                self.composer = (
                    self.history[self.history_index]
                    if self.history_index < len(self.history)
                    else ""
                )
                self.composer_cursor = len(self.composer)
            return
        if key in {curses.KEY_BACKSPACE, 8, 127}:
            if self.composer_cursor > 0:
                self.composer = (
                    self.composer[: self.composer_cursor - 1]
                    + self.composer[self.composer_cursor :]
                )
                self.composer_cursor -= 1
                self._leave_history()
                self._reset_palette()
            return
        if key == curses.KEY_DC:
            self.composer = (
                self.composer[: self.composer_cursor]
                + self.composer[self.composer_cursor + 1 :]
            )
            self._leave_history()
            self._reset_palette()
            return
        if key == "?" and not self.composer:
            self.help_visible = True
            return
        if isinstance(key, str) and key.isprintable():
            self._insert_composer(key)

    def _insert_composer(self, value: str) -> None:
        value = value.replace("\r", "").replace("\n", " ")
        self.composer = (
            self.composer[: self.composer_cursor]
            + value
            + self.composer[self.composer_cursor :]
        )
        self.composer_cursor += len(value)
        self._leave_history()
        self._reset_palette()

    def _palette_entries(self) -> list[tuple[str, str, str]]:
        value = self.composer.strip()
        if " " in value or "\t" in value:
            command, _, argument = value.partition(" ")
            if command in PATH_COMMANDS:
                suggestions = path_suggestions(
                    argument,
                    directories_only=command == "/output",
                    limit=100,
                )
                entries: list[tuple[str, str, str]] = []
                for path in suggestions:
                    is_dir = path.is_dir()
                    literal = str(path) + (os.sep if is_dir else "")
                    display = self._display_path(literal)
                    if is_dir:
                        description = "directory"
                    elif command == "/cookie" and path.suffix.lower() == ".json":
                        description = "JSON cookie file"
                    elif command == "/import":
                        description = "URL text file"
                    else:
                        description = "file"
                    insertion = f"{command} {shlex.quote(literal)}"
                    entries.append((display, description, insertion))
                return entries
            if command in CHOICE_COMMANDS:
                return self._choice_palette_entries(command, argument)
            return []
        if value in CHOICE_COMMANDS:
            return self._choice_palette_entries(value, "")
        if value.startswith("/"):
            return [
                (
                    command,
                    description,
                    command + (" " if command in COMMANDS_WITH_ARGUMENTS else ""),
                )
                for command, description in SLASH_COMMANDS.items()
                if command.startswith(value)
            ]
        if value.startswith("!"):
            return [
                (command, description, command)
                for command, description in BANG_COMMANDS.items()
                if command.startswith(value)
            ]
        return []

    def _choice_palette_entries(
        self,
        command: str,
        argument: str,
    ) -> list[tuple[str, str, str]]:
        prefix = argument.strip().lower()
        if command in CHOICE_COMMANDS:
            return [
                (name, spec.description, f"{command} {name}")
                for name, spec in MODES.items()
                if name.startswith(prefix)
            ]
        return []

    def _display_path(self, value: str) -> str:
        home = str(Path.home())
        return "~" + value[len(home) :] if value.startswith(home + os.sep) else value

    def _reset_palette(self) -> None:
        self.palette_index = 0
        self.palette_navigated = False

    def _leave_history(self) -> None:
        self.history_index = len(self.history)

    def _accept_palette(self, *, execute_exact: bool) -> bool:
        entries = self._palette_entries()
        if not entries:
            return False
        current = self.composer.strip()
        if (
            execute_exact
            and current in (set(SLASH_COMMANDS) | HIDDEN_COMMANDS)
            and not self.palette_navigated
        ):
            return False
        self.palette_index = min(self.palette_index, len(entries) - 1)
        _, _, insertion = entries[self.palette_index]
        command, _, argument = current.partition(" ")
        is_list_palette = " " in current and command in (
            PATH_COMMANDS | CHOICE_COMMANDS
        )
        if execute_exact and is_list_palette and not self.palette_navigated:
            return False
        if current == insertion:
            return not execute_exact
        self.composer = insertion
        self.composer_cursor = len(self.composer)
        self._leave_history()
        self._reset_palette()
        return True

    def _complete_composer(self) -> None:
        value = self.composer
        if not value.startswith("/"):
            return
        if " " not in value:
            matches = [
                name
                for name in SLASH_COMMANDS
                if name.startswith(value)
            ]
            if len(matches) == 1:
                self.composer = matches[0] + " "
                self.composer_cursor = len(self.composer)
                self._leave_history()
            elif matches:
                common = os.path.commonprefix(matches)
                if common:
                    self.composer = common
                    self.composer_cursor = len(common)
                    self._leave_history()
            return
        command, _, argument = value.partition(" ")
        if command in {"/cookie", "/output", "/import"}:
            completed = complete_path(
                argument,
                directories_only=command == "/output",
            )
            self.composer = f"{command} {completed}"
            self.composer_cursor = len(self.composer)
            self._leave_history()

    def _submit_prompt(self, text: str) -> None:
        value = text.strip()
        self.composer = ""
        self.composer_cursor = 0
        self.history_index = len(self.history)
        self._reset_palette()
        if not value:
            return
        if value == "?":
            self.help_visible = True
            return
        if not self.history or self.history[-1] != value:
            self.history.append(value)
        self.history_index = len(self.history)

        lower = value.lower()
        if lower in {"!c", "!cookie"}:
            self._log(value, "command")
            self._open_cookie_editor()
            return
        if lower == "!setup":
            self._log(value, "command")
            self._open_setup_editor()
            return
        if value.startswith("/"):
            self._log(value, "command")
            self._run_slash_command(value)
            return
        if value.startswith("!"):
            self._log(f"Unknown editor command: {value}", "error")
            return
        self._start_download(value)

    def _run_slash_command(self, value: str) -> None:
        try:
            parts = shlex.split(value)
        except ValueError as error:
            self._log(f"Command parse error: {error}", "error")
            return
        if not parts:
            return
        command = parts[0].lower()
        arguments = parts[1:]
        argument = " ".join(arguments)

        if command == "/url":
            if argument:
                self._start_download(argument)
            else:
                self._log("Usage: /url URL", "warning")
        elif command == "/cookie":
            if not argument:
                self._log("Usage: /cookie PATH or /cookie clear", "warning")
            elif argument.lower() == "clear":
                self._clear_cookie()
            else:
                self._configure_cookie(argument)
        elif command == "/output":
            if argument:
                self._configure_output(argument)
            else:
                self._log("Usage: /output PATH", "warning")
        elif command == "/import":
            if argument:
                self._import_url_file(Path(argument).expanduser())
            else:
                self._log("Usage: /import FILE", "warning")
        elif command == "/resume":
            self._open_sessions()
        elif command in {"/quality", "/mode"}:
            self._configure_quality(argument)
        elif command == "/queue":
            self._set_focus("queue" if self.focus != "queue" else "composer")
        elif command == "/clear":
            removed = self.manager.clear_finished()
            self.selected = max(0, min(self.selected, len(self.manager.snapshot()) - 1))
            if removed:
                self._log(f"Cleared {removed} finished download(s)")
            else:
                self._log("No finished downloads to clear")
        elif command == "/doctor":
            self._show_doctor()
        elif command == "/log":
            self.log_visible = True
            self.log_scroll = 0
        elif command in {"/help", "/h"}:
            self.help_visible = True
        elif command in {"/quit", "/q"}:
            self._request_quit()
        else:
            self._log(f"Unknown command: {command}", "error")

    def _open_sessions(self) -> None:
        try:
            sessions = list_sessions(exclude_id=self.manager.session_id)
        except OSError as error:
            self._log(f"Could not read sessions: {error}", "error")
            return
        if not sessions:
            self._log("No past sessions found", "warning")
            return
        self.sessions = sessions
        self.session_index = 0
        self.sessions_visible = True

    def _handle_sessions_key(self, key: int | str) -> None:
        if key in {"\x1b", "\x03", "\x11"}:
            self.sessions_visible = False
            return
        if key in {curses.KEY_UP, "k"}:
            self.session_index = max(0, self.session_index - 1)
            return
        if key in {curses.KEY_DOWN, "j"}:
            self.session_index = min(
                len(self.sessions) - 1, self.session_index + 1
            )
            return
        if isinstance(key, str) and key.isdigit():
            index = int(key) - 1
            if 0 <= index < len(self.sessions):
                self._resume_session(self.sessions[index])
            return
        if key in {"\n", "\r", curses.KEY_ENTER} and self.sessions:
            self._resume_session(self.sessions[self.session_index])

    def _resume_session(self, session: dict[str, Any]) -> None:
        self.sessions_visible = False
        tasks = session.get("tasks")
        records = tasks if isinstance(tasks, list) else []
        restored, finished, duplicates = self.manager.restore_session(records)
        label = session_label(session)
        if restored:
            unfinished = restored - finished
            detail = f", {unfinished} unfinished" if unfinished else ""
            self._log(
                f"Restored {restored} download(s) from {label}{detail}",
                "success",
            )
            self.selected = max(0, len(self.manager.snapshot()) - 1)
            self.queue_follow = True
        elif duplicates:
            self._log(f"{label} is already in the queue", "warning")
        elif finished:
            self._log(f"{label} has no unfinished downloads", "warning")
        else:
            self._log(f"{label} has no downloads to resume", "warning")

    def _configure_quality(self, argument: str) -> None:
        if not argument:
            current = MODES.get(self.download_mode, MODES[DEFAULT_MODE])
            options = ", ".join(MODES)
            self._log(
                f"Quality: {current.label} ({self.download_mode}) "
                f"· options: {options}"
            )
            return
        requested = argument.strip().lower()
        mode = QUALITY_ALIASES.get(requested, requested)
        try:
            resolve_mode(mode, self.url or "https://example.com/v.mp4")
        except DlerError as error:
            self._log(str(error), "error")
            return
        self.download_mode = mode
        self.custom_format = ""
        save_config({"mode": mode, "format": ""})
        self._rebuild_managed_ytdlp_args()
        self._log(f"Quality: {MODES[mode].label} ({mode})", "success")

    def _start_download(
        self,
        source: str,
        *,
        mode_name: str | None = None,
        title: str = "",
        fetch_metadata: bool = True,
    ) -> None:
        try:
            url = normalize_url(source)
        except DlerError as error:
            self._log(str(error), "error")
            return
        usable_cookie = self._usable_cookie()
        self.manager.set_cookie(usable_cookie)
        spec = resolve_mode(mode_name or self.download_mode, url)
        self.manager.download(
            url,
            title or url,
            kind=spec.kind,
            format_selector=self.custom_format or spec.format_selector,
            audio_quality=spec.audio_quality,
        )
        self.url = url
        self.context_url = url
        self.context_urls = {url}
        self.context_seen_tasks = True
        self.mode = "main"
        self.focus = "composer"
        self.composer = ""
        self.composer_cursor = 0
        self.selected = max(0, len(self.manager.snapshot()) - 1)
        self._log(f"Started {spec.label} download: {url}", "success")
        if fetch_metadata:
            self._start_fetch(url, usable_cookie)

    def _usable_cookie(self) -> str | None:
        if not self.cookie_path:
            return None
        try:
            prepare_cookie_file(self.cookie_path)
        except DlerError as error:
            self._log(
                f"Cookie error: {error}. Continuing without the cookie file; "
                "use /cookie PATH or !cookie to fix it.",
                "warning",
            )
            return None
        return self.cookie_path

    def _cookie_label(self) -> str:
        if self.cookie_path:
            return self.cookie_path
        if self.browser_cookie:
            return f"auto · {self.browser_cookie} browser"
        return "(none)"

    def _log_cookie_source(self) -> None:
        if self.cookie_path:
            self._log(f"Cookie file active: {self.cookie_path}", "success")
        elif self.browser_cookie:
            self._log(f"Cookies: auto from {self.browser_cookie}", "success")
        else:
            self._log(
                "No cookies: no supported default browser detected. "
                "Use /cookie PATH or !cookie.",
                "warning",
            )

    def _start_fetch(self, value: str, cookie_path: str | None) -> None:
        def worker() -> None:
            try:
                info = fetch_info(
                    value,
                    cookie_path=cookie_path,
                    extra_ytdlp_args=self.extra_ytdlp_args,
                    browser=None if cookie_path else self.browser_cookie,
                )
            except DlerError as error:
                self.events.put(("metadata", (value, str(error))))
            except Exception as error:
                self.events.put(
                    ("metadata", (value, f"Unexpected metadata error: {error}"))
                )
            else:
                self.events.put(("metadata", (value, info)))

        threading.Thread(target=worker, daemon=True, name="dler-info").start()

    def _configure_cookie(self, value: str) -> None:
        try:
            cookie = resolve_cookie(value, {})
            summary = cookie_summary(cookie)
        except DlerError as error:
            self._log(str(error), "error")
            return
        self.cookie_path = cookie
        self.manager.set_cookie(cookie)
        save_config({"cookie": cookie})
        self._rebuild_managed_ytdlp_args()
        self._log(f"Cookie configured: {summary}", "success")

    def _clear_cookie(self) -> None:
        self.cookie_path = None
        self.manager.set_cookie(None)
        save_config({"cookie": ""})
        self._rebuild_managed_ytdlp_args()
        self._log_cookie_source()

    def _configure_output(self, value: str) -> None:
        try:
            output = resolve_output_dir(value, {})
        except DlerError as error:
            self._log(str(error), "error")
            return
        self.output_dir = output
        self.manager.bind_output(output)
        save_config({"download_dir": str(output)})
        self._rebuild_managed_ytdlp_args()
        self._log(f"Download directory: {output}", "success")

    def _import_url_file(self, path: Path) -> None:
        path = path.expanduser()
        if path.is_dir():
            self._log(
                f"/import expects a URL list file, not a directory: {path}",
                "error",
            )
            return
        try:
            urls = read_url_file(path)
        except DlerError as error:
            self._log(str(error), "error")
            return
        cookie = self._usable_cookie()
        self.manager.set_cookie(cookie)
        normalized_urls = []
        for source in urls:
            url = normalize_url(source)
            normalized_urls.append(url)
            spec = resolve_mode(self.download_mode, url)
            self.manager.add(
                url,
                url,
                kind=spec.kind,
                format_selector=self.custom_format or spec.format_selector,
                audio_quality=spec.audio_quality,
            )
        self.manager.start_all()
        resolved_path = path.resolve()
        self.context_url = str(resolved_path)
        self.context_urls = set(normalized_urls)
        self.context_seen_tasks = True
        self.url = normalized_urls[0]
        self.info = None
        self._start_import_titles(normalized_urls, cookie)
        self._log(
            f"Imported {len(urls)} URL(s) from {path.name}; downloads started",
            "success",
        )

    def _start_import_titles(
        self,
        urls: list[str],
        cookie_path: str | None,
    ) -> None:
        def worker() -> None:
            for url in urls:
                try:
                    info = fetch_info(
                        url,
                        cookie_path=cookie_path,
                        extra_ytdlp_args=self.extra_ytdlp_args,
                        browser=None if cookie_path else self.browser_cookie,
                    )
                except Exception:
                    continue
                self.events.put(("task_title", (url, info.title, info.size)))

        threading.Thread(
            target=worker,
            daemon=True,
            name="dler-import-info",
        ).start()

    def _play(self, source: str) -> None:
        if not source:
            self._log("No URL to play", "warning")
            return
        executable = shutil.which("mpv")
        if not executable:
            self._log("mpv is not installed", "error")
            return
        command = [executable]
        usable_cookie = self._usable_cookie()
        if usable_cookie:
            try:
                prepared_cookie = prepare_cookie_file(usable_cookie)
            except DlerError as error:
                self._log(str(error), "error")
                return
            command.append(f"--ytdl-raw-options=cookies={prepared_cookie}")
        command.extend(["--force-window=yes", source])
        self._log("Opening in mpv...")
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            self._log(f"Could not start mpv: {error}", "error")
            return
        self._log("Opened in mpv")

    def _poll_tasks(self) -> None:
        tasks = self.manager.snapshot()
        signature = tuple(
            (
                task["id"],
                task["status"],
                task["progress"],
                task["speed"],
                task["eta"],
                task["error"],
            )
            for task in tasks
        )
        if signature != self._task_signature:
            self._task_signature = signature
            self._ui_dirty = True
        current_ids = set()
        for task in tasks:
            task_id = str(task["id"])
            current_ids.add(task_id)
            status = str(task["status"])
            previous = self.seen_statuses.get(task_id)
            if status != previous:
                if status == "completed":
                    self._log(f"Completed: {task['title']}", "success")
                elif status == "error":
                    error_text = str(task["error"])
                    lowered = error_text.lower()
                    if any(
                        marker in lowered
                        for marker in (
                            "cookie",
                            "login",
                            "sign in",
                            "authentication",
                            "permission",
                        )
                    ):
                        error_text += (
                            " | Use /cookie PATH or !cookie to update the Cookie file."
                        )
                    self._log(f"Download failed: {error_text}", "error")
            self.seen_statuses[task_id] = status
        for task_id in list(self.seen_statuses):
            if task_id not in current_ids:
                self.seen_statuses.pop(task_id, None)
        if self.context_urls:
            terminal_statuses = {"completed", "error", "cancelled"}
            related = [
                task for task in tasks if task["url"] in self.context_urls
            ]
            if related:
                self.context_seen_tasks = True
            unfinished = any(
                task["status"] not in terminal_statuses for task in related
            )
            if self.context_seen_tasks and not unfinished:
                self.context_url = ""
                self.context_urls.clear()
                self.context_seen_tasks = False
                self._ui_dirty = True

    def _show_doctor(self) -> None:
        checks = doctor_checks(
            output_dir=self.output_dir,
            cookie_path=self.cookie_path,
            browser_cookie=self.browser_cookie,
        )
        for check in checks:
            style = "success" if check["ok"] else "error"
            suffix = f" ({check['hint']})" if check["hint"] else ""
            self._log(f"{check['name']}: {check['value']}{suffix}", style)

    def _request_quit(self) -> None:
        if self.manager.active_count() == 0:
            self.running = False
            return
        if self.quit_armed:
            self.running = False
            return
        self.quit_armed = True
        self._log("Downloads active. Use /quit again to exit.", "warning")

    def _open_cookie_editor(self) -> None:
        path = (
            Path(self.cookie_path).expanduser()
            if self.cookie_path
            else default_cookie_path()
        )
        expect_json = path.suffix.lower() == ".json"
        if path.exists():
            try:
                content = path.read_text(encoding="utf-8-sig")
            except OSError as error:
                self._log(f"Could not read cookie file: {error}", "error")
                return
            expect_json = expect_json or content.lstrip().startswith(("{", "["))
            if expect_json:
                try:
                    content = json.dumps(
                        json.loads(content),
                        ensure_ascii=False,
                        indent=2,
                    ) + "\n"
                except json.JSONDecodeError:
                    pass
            self._open_editor("cookie", path, content, cookie_json=expect_json)
        else:
            content = "# Netscape HTTP Cookie File\n"
            self._open_editor("cookie", path, content, cookie_json=False)

    def _open_setup_editor(self) -> None:
        self._refresh_setup_state()
        self._rebuild_managed_ytdlp_args()
        path = ensure_ytdlp_config()
        try:
            content = self._sync_setup_editor_content(
                path.read_text(encoding="utf-8")
            )
        except (DlerError, OSError) as error:
            self._log(f"Could not read shared config: {error}", "error")
            return
        self._open_editor("setup", path, content, cookie_json=False)

    def _refresh_setup_state(self) -> None:
        """Reload shared CLI/TUI settings before displaying the setup editor."""
        config = load_config()
        mode = str(config.get("mode") or self.download_mode).strip().lower()
        if mode in MODES:
            self.download_mode = mode
        self.custom_format = str(config.get("format") or "").strip()
        try:
            self.output_dir = resolve_output_dir(None, config)
        except DlerError:
            pass
        try:
            cookie = resolve_cookie(None, config)
        except DlerError as error:
            self._log(f"Could not refresh Cookie settings: {error}", "warning")
        else:
            if cookie or not self.cookie_path:
                self.cookie_path = cookie
        self.browser_cookie = detect_default_browser(config)
        if self.cookie_path:
            self.browser_cookie = None
        self.manager.set_cookie(self.cookie_path)
        self.manager.set_browser_cookie(self.browser_cookie)
        try:
            self.extra_ytdlp_args = read_ytdlp_args()
        except DlerError as error:
            self._log(f"Could not refresh yt-dlp setup: {error}", "warning")
        else:
            self.manager.set_extra_ytdlp_args(self.extra_ytdlp_args)
        if not self.extra_ytdlp_args:
            self._ensure_ytdlp_args_file()

    def _default_ytdlp_args(self) -> list[str]:
        spec = resolve_mode(
            self.download_mode,
            self.context_url or self.url or "https://example.com/v.mp4",
        )
        args: list[str] = []
        if spec.audio:
            args.extend(
                [
                    "--format",
                    "ba/b",
                    "--extract-audio",
                    "--audio-format",
                    "mp3",
                    "--audio-quality",
                    spec.audio_quality,
                ]
            )
        else:
            args.extend(
                [
                    "--format",
                    self.custom_format or spec.format_selector or "bv*+ba/b",
                ]
            )
        if self.cookie_path:
            try:
                cookie_path = prepare_cookie_file(self.cookie_path)
            except DlerError:
                cookie_path = None
            if cookie_path:
                args.extend(["--cookies", str(cookie_path)])
        elif self.browser_cookie:
            args.extend(
                ["--cookies-from-browser", self.browser_cookie]
            )
        args.extend(
            [
                "--output",
                str(self.output_dir / "%(title)s.%(ext)s"),
            ]
        )
        return args

    def _ensure_ytdlp_args_file(self) -> None:
        if self.extra_ytdlp_args:
            atomic_write_text(
                ensure_ytdlp_config(),
                format_ytdlp_args(self.extra_ytdlp_args),
                private=True,
            )
            return
        args = self._default_ytdlp_args()
        if not args:
            return
        path = ensure_ytdlp_config()
        atomic_write_text(path, format_ytdlp_args(args), private=True)
        self.extra_ytdlp_args = args
        self.manager.set_extra_ytdlp_args(args)

    def _rebuild_managed_ytdlp_args(self) -> None:
        managed_with_value = {
            "--format",
            "-f",
            "--cookies",
            "--cookies-from-browser",
            "--output",
            "-o",
            "--paths",
            "-P",
            "--audio-format",
            "--audio-quality",
        }
        managed_flags = {"--extract-audio", "-x"}
        extras: list[str] = []
        index = 0
        current = list(getattr(self, "extra_ytdlp_args", []))
        while index < len(current):
            value = current[index]
            if value in managed_flags or any(
                value.startswith(option + "=")
                for option in managed_with_value
                if option.startswith("--")
            ):
                index += 1
                continue
            if value in managed_with_value:
                index += 2
                continue
            extras.append(value)
            index += 1
        args = [*self._default_ytdlp_args(), *extras]
        atomic_write_text(
            ensure_ytdlp_config(),
            format_ytdlp_args(args),
            private=True,
        )
        self.extra_ytdlp_args = args
        self.manager.set_extra_ytdlp_args(args)
        self._ui_dirty = True

    def _sync_setup_editor_content(self, content: str) -> str:
        # Preserve the user's comments and blank lines; only trailing
        # whitespace is normalized. parse_ytdlp_args_text ignores them.
        lines = [line.rstrip() for line in content.splitlines()]
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join(lines) + ("\n" if lines else "")

    def _open_editor(
        self,
        kind: str,
        path: Path,
        content: str,
        *,
        cookie_json: bool,
    ) -> None:
        self.mode = "editor"
        self.editor_kind = kind
        self.editor_path = path
        self.editor_lines = content.splitlines() or [""]
        self.editor_row = 0
        self.editor_col = 0
        self.editor_scroll = 0
        self.editor_dirty = False
        self.editor_exit_armed = False
        self.editor_cookie_json = cookie_json
        self.editor_status = (
            f"Cookie editor · {path} · active source: {self._cookie_label()}"
            if kind == "cookie"
            else f"yt-dlp arguments · {path}"
        )

    def _handle_editor_key(self, key: int | str) -> None:
        if key == "\x13":
            self._save_editor()
            return
        if key in {"\x11"}:
            self._leave_editor()
            return
        if key == "\x1b":
            self._leave_editor()
            return
        if key == "\x16":
            self._editor_paste(self._paste_clipboard())
            return
        if key == "\t":
            self._editor_insert("    ")
            return
        if key in {curses.KEY_UP}:
            self._editor_move_vertical(-1)
            return
        if key in {curses.KEY_DOWN}:
            self._editor_move_vertical(1)
            return
        if key in {curses.KEY_LEFT}:
            if self.editor_col > 0:
                self.editor_col -= 1
            elif self.editor_row > 0:
                self.editor_row -= 1
                self.editor_col = len(self.editor_lines[self.editor_row])
            return
        if key in {curses.KEY_RIGHT}:
            line = self.editor_lines[self.editor_row]
            if self.editor_col < len(line):
                self.editor_col += 1
            elif self.editor_row + 1 < len(self.editor_lines):
                self.editor_row += 1
                self.editor_col = 0
            return
        if key in {curses.KEY_HOME}:
            self.editor_col = 0
            return
        if key in {curses.KEY_END}:
            self.editor_col = len(self.editor_lines[self.editor_row])
            return
        if key == curses.KEY_PPAGE:
            self._editor_move_vertical(-12)
            return
        if key == curses.KEY_NPAGE:
            self._editor_move_vertical(12)
            return
        if key in {"\n", "\r"}:
            self._editor_newline()
            return
        if key in {curses.KEY_BACKSPACE, 8, 127}:
            self._editor_backspace()
            return
        if key == curses.KEY_DC:
            self._editor_delete()
            return
        if isinstance(key, str) and key.isprintable():
            self._editor_insert(key)

    def _editor_insert(self, value: str) -> None:
        line = self.editor_lines[self.editor_row]
        self.editor_lines[self.editor_row] = (
            line[: self.editor_col] + value + line[self.editor_col :]
        )
        self.editor_col += len(value)
        self.editor_dirty = True
        self.editor_exit_armed = False

    def _editor_newline(self) -> None:
        line = self.editor_lines[self.editor_row]
        before = line[: self.editor_col]
        after = line[self.editor_col :]
        self.editor_lines[self.editor_row] = before
        self.editor_lines.insert(self.editor_row + 1, after)
        self.editor_row += 1
        self.editor_col = 0
        self.editor_dirty = True
        self.editor_exit_armed = False

    def _editor_backspace(self) -> None:
        if self.editor_col > 0:
            line = self.editor_lines[self.editor_row]
            self.editor_lines[self.editor_row] = (
                line[: self.editor_col - 1] + line[self.editor_col :]
            )
            self.editor_col -= 1
        elif self.editor_row > 0:
            previous = self.editor_lines[self.editor_row - 1]
            current = self.editor_lines.pop(self.editor_row)
            self.editor_row -= 1
            self.editor_col = len(previous)
            self.editor_lines[self.editor_row] = previous + current
        else:
            return
        self.editor_dirty = True
        self.editor_exit_armed = False

    def _editor_delete(self) -> None:
        line = self.editor_lines[self.editor_row]
        if self.editor_col < len(line):
            self.editor_lines[self.editor_row] = (
                line[: self.editor_col] + line[self.editor_col + 1 :]
            )
            self.editor_dirty = True
        elif self.editor_row + 1 < len(self.editor_lines):
            self.editor_lines[self.editor_row] = (
                line + self.editor_lines.pop(self.editor_row + 1)
            )
            self.editor_dirty = True
        self.editor_exit_armed = False

    def _editor_move_vertical(self, delta: int) -> None:
        self.editor_row = max(
            0,
            min(len(self.editor_lines) - 1, self.editor_row + delta),
        )
        self.editor_col = min(
            self.editor_col,
            len(self.editor_lines[self.editor_row]),
        )

    def _editor_paste(self, value: str) -> None:
        if not value:
            return
        parts = value.replace("\r", "").split("\n")
        line = self.editor_lines[self.editor_row]
        before = line[: self.editor_col]
        after = line[self.editor_col :]
        row = self.editor_row
        if len(parts) == 1:
            replacement = [before + parts[0] + after]
            self.editor_col += len(parts[0])
        else:
            replacement = [before + parts[0], *parts[1:-1], parts[-1] + after]
            self.editor_row += len(replacement) - 1
            self.editor_col = len(parts[-1])
        self.editor_lines[row : row + 1] = replacement
        self.editor_dirty = True
        self.editor_exit_armed = False

    def _leave_editor(self) -> None:
        if self.editor_dirty and not self.editor_exit_armed:
            self.editor_exit_armed = True
            self.editor_status = "Unsaved changes: Ctrl+S saves, Esc again discards"
            return
        self.mode = "main"
        self.editor_dirty = False
        self.editor_exit_armed = False
        self._log("Editor closed")

    def _save_editor(self) -> None:
        content = "\n".join(self.editor_lines) + "\n"
        try:
            if self.editor_kind == "cookie":
                kind, count = inspect_cookie_text(
                    content,
                    expect_json=self.editor_cookie_json,
                )
                if kind == "JSON":
                    content = json.dumps(
                        json.loads(content),
                        ensure_ascii=False,
                        indent=2,
                    ) + "\n"
                    self.editor_lines = content.splitlines() or [""]
                    self._clamp_editor_cursor()
                atomic_write_text(self.editor_path, content, private=True)
                self.cookie_path = str(self.editor_path.resolve())
                self.manager.set_cookie(self.cookie_path)
                save_config({"cookie": self.cookie_path})
                self._rebuild_managed_ytdlp_args()
                self.editor_status = f"Saved {kind} · {count} cookies"
                self._log(
                    f"Cookie saved: {kind} · {count} cookies",
                    "success",
                )
            else:
                cleaned = self._sync_setup_editor_content(content)
                args = parse_ytdlp_args_text(cleaned)
                atomic_write_text(self.editor_path, cleaned, private=True)
                self.extra_ytdlp_args = args
                self.manager.set_extra_ytdlp_args(args)
                self.editor_lines = cleaned.splitlines() or [""]
                self._clamp_editor_cursor()
                self._ui_dirty = True
                count = len(args)
                self.editor_status = f"Saved yt-dlp setup · {count} arguments"
                self._log(
                    f"yt-dlp setup saved: {count} arguments",
                    "success",
                )
        except (DlerError, json.JSONDecodeError, OSError) as error:
            self.editor_status = f"Save failed: {error}"
            self._log(f"Editor save failed: {error}", "error")
            self.editor_exit_armed = False
            return
        self.editor_dirty = False
        self.editor_exit_armed = False

    def _clamp_editor_cursor(self) -> None:
        if not getattr(self, "editor_lines", None):
            self.editor_lines = [""]
        row = getattr(self, "editor_row", 0)
        col = getattr(self, "editor_col", 0)
        self.editor_row = max(0, min(row, len(self.editor_lines) - 1))
        self.editor_col = max(
            0, min(col, len(self.editor_lines[self.editor_row]))
        )

    def _paste_clipboard(self) -> str:
        for command in (
            ["wl-paste", "--no-newline"],
            ["xclip", "-selection", "clipboard", "-o"],
            ["xsel", "--clipboard", "--output"],
        ):
            if not shutil.which(command[0]):
                continue
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0:
                return result.stdout
        self._log("No clipboard tool found", "warning")
        return ""

    def _log(self, message: str, style: str = "info") -> None:
        source = str(message)
        if style != "error":
            source = URL_IN_TEXT_RE.sub(
                lambda match: shorten_url(match.group(0), 64),
                source,
            )
        normalized = "\n".join(
            " ".join(line.split())
            for line in source.splitlines()
            if line.strip()
        )
        if normalized:
            self.messages.append((normalized, style))

    def _render(self) -> None:
        self._sync_terminal_size()
        height, width = self.screen.getmaxyx()
        if (height, width) != self._screen_size:
            self._screen_size = (height, width)
            self._ui_dirty = True
            try:
                self.screen.clear()
            except curses.error:
                pass
        left, column_width = content_bounds(width)
        self._origin_x = left
        self._content_width = column_width
        spinner = int(time.monotonic() * 4) % 4
        if spinner != self._spinner_value:
            self._spinner_value = spinner
            self.spinner_index = spinner
            if self.manager.active_count():
                self._ui_dirty = True
        if self._ui_dirty:
            self.screen.erase()
            if height < MIN_UI_HEIGHT or width < MIN_UI_WIDTH:
                self._add(
                    0,
                    0,
                    fit_text(
                        f"Terminal is too small. Resize to at least "
                        f"{MIN_UI_WIDTH}x{MIN_UI_HEIGHT}.",
                        column_width,
                    ),
                    "warning",
                )
            else:
                if self.mode == "editor":
                    self._draw_editor(height, column_width)
                else:
                    self._draw_main(height, column_width)
                    if self._palette_entries():
                        self._draw_palette(height, column_width)
                if self.help_visible:
                    self._draw_help(height, column_width)
                if self.log_visible:
                    self._draw_log(height, column_width)
                if self.sessions_visible:
                    self._draw_sessions(height, column_width)
                self._position_cursor(height, column_width)
            self._ui_dirty = False
            self.screen.refresh()

    def _sync_terminal_size(self) -> None:
        """Keep curses geometry in sync when the terminal is resized."""
        try:
            actual = os.get_terminal_size(sys.stdout.fileno())
            current = self.screen.getmaxyx()
        except (OSError, ValueError, curses.error):
            return
        target = (actual.lines, actual.columns)
        if target == current or min(target) <= 0:
            return
        try:
            if hasattr(curses, "resizeterm"):
                curses.resizeterm(*target)
            else:
                curses.resize_term(*target)
        except curses.error:
            return
        self._ui_dirty = True

    def _draw_main(self, height: int, width: int) -> None:
        tasks = self.manager.snapshot()
        self._draw_header(width)
        self._draw_rule(1, width)
        self._draw_context(width)
        self._draw_rule(5, width)
        content_top = 7
        content_bottom = height - 7
        if self.focus == "queue":
            self._draw_queue(content_top, content_bottom, width, queue_mode=True)
        elif tasks:
            self._draw_queue(content_top, content_bottom, width, queue_mode=False)
        else:
            self._draw_empty_queue(content_top, content_bottom, width)
        self._draw_rule(height - 7, width)
        self._draw_status(height - 6, width)
        self._draw_composer(height, width)
        self._draw_footer(height - 1, width)

    def _draw_header(self, width: int) -> None:
        title = f"dler {__version__}"
        active = self.manager.active_count()
        if active:
            state = f"{active} active"
        else:
            state = "idle"
        suffix = "  [QUEUE]" if self.focus == "queue" else ""
        right = f"● {state}{suffix}"
        self._add(0, 2, title, "text", bold=True)
        self._add(
            0,
            max(2, width - display_width(right) - 2),
            right,
            "dim",
        )

    def _draw_rule(self, y: int, width: int) -> None:
        self._add(y, 0, "─" * width, "rule")

    def _draw_context(self, width: int) -> None:
        label_x = 2
        value_x = 13
        value_width = max(1, width - value_x - 2)
        self._add(2, label_x, "URL", "dim")
        context_url = self.context_url
        if context_url.startswith(("http://", "https://")):
            url_value = shorten_url(context_url, value_width)
        elif context_url:
            url_value = self._display_path(context_url)
        else:
            url_value = "(none)"
        self._add(
            2,
            value_x,
            fit_text(
                url_value,
                value_width,
            ),
            "text" if context_url else "dim",
        )
        self._add(3, label_x, "Cookie", "dim")
        cookie = self._display_path(self._cookie_label())
        cookie_width = max(1, value_width - 2)
        cookie_text = fit_text(cookie, cookie_width)
        self._add(
            3,
            value_x,
            cookie_text,
            "text" if self.cookie_path or self.browser_cookie else "dim",
        )
        if self.cookie_path or self.browser_cookie:
            marker_x = value_x + display_width(cookie_text) + 1
            if marker_x < width - 2:
                self._add(3, marker_x, "✓", "success")
        self._add(4, label_x, "Output", "dim")
        self._add(
            4,
            value_x,
            fit_text(self._display_path(str(self.output_dir)), value_width),
            "text",
        )

    def _draw_status(self, y: int, width: int) -> None:
        if not self.messages:
            return
        message, style = self.messages[-1]
        marker = {
            "error": "✕",
            "success": "✓",
            "warning": "!",
            "command": "›",
        }.get(style, "•")
        marker_style = (
            "error"
            if style == "error"
            else "success"
            if style == "success"
            else "dim"
        )
        self._add(y, 2, marker, marker_style)
        display_message = (
            summarize_error(message) if style == "error" else message
        )
        self._add(
            y,
            4,
            fit_text(display_message, max(1, width - 6)),
            "error" if style == "error" else "text",
        )

    def _draw_queue(
        self,
        top: int,
        bottom: int,
        width: int,
        *,
        queue_mode: bool,
    ) -> None:
        tasks = self.manager.snapshot()
        if not tasks:
            self._draw_empty_queue(top, bottom, width)
            return
        self.selected = max(0, min(self.selected, len(tasks) - 1))
        body_top = top + 2
        visible_count = max(1, (bottom - body_top) // 2)
        header = "QUEUE" if queue_mode else "DOWNLOADS"
        self._add(top, 2, header, "text", bold=True)

        if not queue_mode:
            self._draw_sections(tasks, top, bottom, width)
            return

        start, self.selected = queue_window(
            tasks,
            self.selected,
            visible_count,
            self.queue_follow,
        )
        stats = f"{len(tasks)} total · {self.manager.active_count()} active"
        stats += f" · selected {self.selected + 1}"
        hidden_above = start
        hidden_below = max(0, len(tasks) - start - visible_count)
        if hidden_above:
            stats += f" · ↑{hidden_above}"
        if hidden_below:
            stats += f" · ↓{hidden_below}"
        self._add(
            top,
            max(2, width - display_width(stats) - 2),
            stats,
            "dim",
        )
        self._draw_queue_keys(top + 1, width)
        # TODO: Per-row dynamic key hints are intentionally undecided.
        for offset, absolute in enumerate(
            range(start, min(start + visible_count, len(tasks)))
        ):
            row = body_top + offset * 2
            if row + 1 >= bottom:
                break
            self._draw_task_row(tasks, absolute, row, width, queue_mode=True)

    def _draw_sections(
        self,
        tasks: list[dict[str, Any]],
        top: int,
        bottom: int,
        width: int,
    ) -> None:
        body_top = top + 2
        active, queued, done = main_view_sections(tasks)
        preferred = queued or active or done
        all_indices = active + queued + done
        if self.queue_follow or self.selected not in all_indices:
            self.selected = preferred[-1] if preferred else 0
        stats = (
            f"{len(tasks)} total · {len(active)} active"
            f" · {len(queued)} queued · {len(done)} done"
        )
        self._add(
            top,
            max(2, width - display_width(stats) - 2),
            stats,
            "dim",
        )
        hint = "wheel: hover a section · Tab queue"
        self._add(
            top + 1,
            max(2, width - display_width(hint) - 2),
            hint,
            "dim",
        )
        sections = (
            ("ACTIVE", active, "accent"),
            ("QUEUED", queued, "text"),
            ("DONE", done, "dim"),
        )
        visible = [section for section in sections if section[1]]
        overhead = len(visible) + max(0, len(visible) - 1)
        capacity = max(0, (bottom - body_top - overhead) // 2)
        alloc = allocate_sections(
            len(active),
            len(queued),
            len(done),
            capacity,
        )
        self.section_bounds = []
        row = body_top
        drawn = 0
        for (label, indices, style), limit in zip(sections, alloc):
            if not indices or limit <= 0 or row >= bottom:
                continue
            if drawn:
                row += 1
            if row >= bottom:
                break
            drawn += 1
            header_row = row
            self._draw_section_header(row, width, label, len(indices), style)
            row += 1
            if self.selected in indices:
                start = indices.index(self.selected) - limit + 1
            else:
                start = len(indices) - limit
            start = max(0, min(start, len(indices) - limit))
            last_row = header_row
            for absolute in indices[start : start + limit]:
                if row + 1 >= bottom:
                    break
                self._draw_task_row(
                    tasks,
                    absolute,
                    row,
                    width,
                    queue_mode=False,
                    active_bars=True,
                )
                last_row = row + 1
                row += 2
            self.section_bounds.append((label, header_row, last_row))

    def _draw_section_header(
        self,
        row: int,
        width: int,
        label: str,
        count: int,
        style: str,
    ) -> None:
        text = f"{label} · {count}"
        self._add(row, 2, text, style, bold=True)
        rule_start = 2 + display_width(text) + 2
        if rule_start < width - 2:
            self._add(
                row,
                rule_start,
                "─" * (width - rule_start - 2),
                "rule",
            )

    def _draw_task_row(
        self,
        tasks: list[dict[str, Any]],
        absolute: int,
        row: int,
        width: int,
        *,
        queue_mode: bool,
        active_bars: bool = False,
    ) -> None:
        task = tasks[absolute]
        status = str(task["status"])
        progress = float(task["progress"])
        selected = absolute == self.selected
        selected_bg = "selection_queue" if queue_mode else "selection"
        selected_dim = "selection_queue_dim" if queue_mode else "selection_dim"
        selected_error = (
            "error_queue_selection" if queue_mode else "error_selection"
        )
        selected_success = (
            "success_queue_selection" if queue_mode else "success_selection"
        )
        selected_accent = (
            "selection_queue_accent" if queue_mode else "selection_accent"
        )
        if selected:
            self._fill_row(row, width, selected_bg)
            self._fill_row(row + 1, width, selected_bg)
            self._add(row, 0, "▌", selected_accent)
            self._add(row + 1, 0, "▌", selected_accent)
        if status == "completed":
            marker, marker_style = "✓", "success"
        elif status == "error":
            marker, marker_style = "✕", "error"
        elif status == "cancelled":
            marker, marker_style = "⊘", "dim"
        elif status == "paused":
            marker, marker_style = "Ⅱ", "dim"
        elif status in {"starting", "downloading"}:
            marker, marker_style = "↓", "dim"
        else:
            marker, marker_style = "○", "dim"
        if selected:
            if marker_style == "success":
                marker_style = selected_success
            elif marker_style == "error":
                marker_style = selected_error
            else:
                marker_style = selected_dim
        self._add(row, 2, marker, marker_style)
        if status == "downloading":
            suffix = f"{progress:3.0f}%"
        elif status == "completed":
            suffix = "done"
        elif status == "error":
            suffix = "failed"
        elif status == "cancelled":
            suffix = "cancelled"
        elif status == "paused":
            suffix = "paused"
        else:
            suffix = "queued"
        suffix_x = max(8, width - display_width(suffix) - 2)
        title_width = max(1, suffix_x - 5)
        raw_title = str(task["title"])
        displayed_title = (
            shorten_url(raw_title, max(24, title_width))
            if raw_title.startswith(("http://", "https://"))
            else raw_title
        )
        title = fit_text(displayed_title, title_width)
        self._add(
            row,
            4,
            title,
            selected_bg if selected else "text",
        )
        self._add(
            row,
            suffix_x,
            suffix,
            selected_dim if selected else "dim",
        )
        show_bar = not active_bars or status in ACTIVE_QUEUE_STATUSES
        if show_bar:
            bar_width = max(12, min(38, width // 2 - 8))
            self._draw_progress(
                row + 1,
                4,
                bar_width,
                progress,
                selected=selected,
                queue_mode=queue_mode,
            )
            detail_x = 4 + bar_width + 2
            detail_width = max(1, width - bar_width - 8)
        else:
            detail_x = 4
            detail_width = max(1, width - 8)
        size = str(task.get("size") or "")
        if status == "downloading":
            detail = (
                f"{task['speed'] or '--'} · ETA {task['eta'] or '--'}"
                f" · size {size or '--'}"
            )
            detail_style = selected_dim if selected else "dim"
        elif status == "error":
            detail = summarize_error(str(task["error"] or "download failed"))
            detail_style = selected_error if selected else "error"
        elif status == "completed":
            detail = f"completed · size {size or '--'}"
            detail_style = selected_dim if selected else "dim"
        elif status == "cancelled":
            detail = f"cancelled · size {size}" if size else "cancelled"
            detail_style = selected_dim if selected else "dim"
        elif status == "paused":
            detail = f"paused · size {size}" if size else "paused"
            detail_style = selected_dim if selected else "dim"
        else:
            detail = f"waiting · size {size}" if size else "waiting"
            detail_style = selected_dim if selected else "dim"
        self._add(
            row + 1,
            detail_x,
            fit_text(detail, detail_width),
            detail_style,
        )

    def _draw_empty_queue(self, top: int, bottom: int, width: int) -> None:
        self._add(top, 2, "DOWNLOADS", "text", bold=True)
        stats = "0 total · 0 active"
        self._add(
            top,
            max(2, width - display_width(stats) - 2),
            stats,
            "dim",
        )
        available = max(1, bottom - top - 2)
        title = "No downloads yet"
        hint = "Paste a URL and press Enter"
        first_row = top + 2 + max(0, (available - 8) // 2)
        self._add(
            first_row,
            max(1, (width - display_width(title)) // 2),
            title,
            "text",
            bold=True,
        )
        self._add(
            first_row + 1,
            max(1, (width - display_width(hint)) // 2),
            hint,
            "muted",
        )
        commands = [
            ("/quality", "set download quality"),
            ("/import FILE", "import multiple URLs"),
            ("/resume", "pick a past session"),
            ("/output PATH", "change output directory"),
            ("/cookie", "set cookie file path or clear"),
            ("!setup", "configure yt-dlp"),
        ]
        for index, (command, description) in enumerate(commands):
            row = first_row + 3 + index
            if row >= bottom:
                break
            command_width = 16
            group_width = command_width + 31
            left = max(1, (width - group_width) // 2)
            self._add(
                row,
                left,
                f"{command:<{command_width}}",
                "surface_accent",
                bold=True,
            )
            self._add(
                row,
                left + command_width,
                fit_text(description, max(1, width - left - command_width - 1)),
                "text",
            )

    def _draw_progress(
        self,
        y: int,
        x: int,
        width: int,
        progress: float,
        *,
        selected: bool = False,
        queue_mode: bool = False,
    ) -> None:
        done, todo = progress_segments(progress, width)
        if selected:
            accent_style = (
                "selection_queue_accent" if queue_mode else "selection_accent"
            )
            todo_style = (
                "progress_todo_queue" if queue_mode else "progress_todo_selection"
            )
        else:
            accent_style = "accent"
            todo_style = "progress_todo"
        self._add(y, x, done, accent_style)
        self._add(y, x + display_width(done), todo, todo_style)

    def _draw_queue_keys(self, y: int, width: int) -> None:
        entries = (
            ("↑↓", "select"),
            ("p", "play"),
            ("s", "stop"),
            ("d", "delete"),
            ("r", "retry"),
            ("Esc", "back"),
        )
        x = 2
        for key, label in entries:
            if x >= width - 2:
                break
            key_style = "accent" if len(key) == 1 and key.isalpha() else "text"
            self._add(y, x, key, key_style)
            x += display_width(key) + 1
            self._add(y, x, label, "dim")
            x += display_width(label) + 3

    def _draw_composer(self, height: int, width: int) -> None:
        top = height - 4
        box_width = max(4, width - 1)
        focused = self.focus == "composer"
        border_style = "accent" if focused else "dim"
        top_border = "╭" + "─" * (box_width - 2) + "╮"
        bottom_border = "╰" + "─" * (box_width - 2) + "╯"
        self._add(top, 0, top_border, border_style)
        value = self.composer
        self._fill_row(top + 1, width, "background")
        self._add(top + 1, 0, "│", border_style)
        if self.focus == "queue":
            text = "Queue mode · Esc to go back and type a URL"
            self._add(top + 1, 3, fit_text(text, width - 6), "dim")
            self._add(top + 1, width - 2, "│", border_style)
            self._add(top + 2, 0, bottom_border, border_style)
            return
        label = (
            "COMMAND"
            if value.startswith("/")
            else "ACTION"
            if value.startswith("!")
            else "URL"
        )
        prefix = f"> [{label}] "
        prefix_width = display_width(prefix)
        available = max(1, width - prefix_width - 3)
        visible, _ = self._view_around_cursor(
            value, self.composer_cursor, available
        )
        self._add(top + 1, 2, ">", "dim")
        self._add(top + 1, 4, f"[{label}]", "dim")
        display_value = visible
        if not display_value:
            display_value = fit_text(
                "Paste a URL, or type / for commands",
                available,
            )
        self._add(
            top + 1,
            2 + prefix_width,
            display_value,
            "text" if value else "dim",
        )
        self._add(top + 1, width - 2, "│", border_style)
        self._add(top + 2, 0, bottom_border, border_style)

    def _view_around_cursor(
        self, text: str, cursor: int, width: int
    ) -> tuple[str, int]:
        cursor = max(0, min(cursor, len(text)))
        if display_width(text) <= width:
            return text, display_width(text[:cursor])
        start = 0
        while (
            start < cursor
            and display_width(text[start:cursor]) > max(0, width - 2)
        ):
            start += 1
        leading = start > 0
        budget = max(1, width - (1 if leading else 0))
        visible_body = slice_cells(text[start:], budget)
        trailing = start + len(visible_body) < len(text)
        if trailing:
            visible_body = slice_cells(
                visible_body, max(0, budget - 1)
            )
        prefix = "…" if leading else ""
        suffix = "…" if trailing else ""
        view = prefix + visible_body + suffix
        return view, display_width(prefix + text[start:cursor])

    def _draw_palette(self, height: int, width: int) -> None:
        entries = self._palette_entries()
        if not entries:
            return
        self.palette_index = min(self.palette_index, len(entries) - 1)
        box_width = max(28, width - 2)
        bottom = height - 8
        minimum_top = 7
        available_rows = max(1, bottom - minimum_top - 1)
        visible_cap = min(10, available_rows)
        start, visible = palette_window(
            len(entries),
            self.palette_index,
            visible_cap,
        )
        box_height = visible + 2
        top = max(minimum_top, bottom - box_height + 1)
        self._add(
            top,
            0,
            "╭" + "─" * (box_width - 2) + "╮",
            "dim",
        )
        command_prefix, _, _ = self.composer.strip().partition(" ")
        if command_prefix in PATH_COMMANDS:
            palette_title = " PATH · Tab/↑↓ select "
        elif command_prefix in {"/mode", "/quality"}:
            palette_title = " QUALITY · Tab/↑↓ select "
        elif self.composer.strip().startswith("!"):
            palette_title = " EDITORS · Enter select "
        else:
            palette_title = " COMMANDS · Enter select "
        self._add(top, 2, palette_title, "text", bold=True)
        if len(entries) > visible:
            position = f" {start + 1}-{start + visible}/{len(entries)} "
            self._add(
                top,
                max(2, box_width - display_width(position) - 2),
                position,
                "dim",
            )
        description_x = min(32, max(19, width // 3))
        for row in range(visible):
            index = start + row
            display, description, _ = entries[index]
            selected = index == self.palette_index
            row_style = "selection" if selected else "background"
            self._fill_row(top + 1 + row, box_width, row_style)
            self._add(
                top + 1 + row,
                0,
                "│",
                "dim",
            )
            if selected:
                self._add(top + 1 + row, 0, "▌", "selection_accent")
            self._add(
                top + 1 + row,
                2,
                fit_text(display, max(1, description_x - 3)),
                (
                    "selection_accent"
                    if selected and display.startswith(("/", "!"))
                    else "selection"
                    if selected
                    else "surface_accent"
                    if display.startswith(("/", "!"))
                    else "text"
                ),
                bold=True,
            )
            self._add(
                top + 1 + row,
                description_x,
                fit_text(
                    description,
                    max(0, box_width - description_x - 2),
                ),
                "selection" if selected else "text",
            )
            self._add(top + 1 + row, box_width - 1, "│", "dim")
        self._add(
            top + box_height - 1,
            0,
            "╰" + "─" * (box_width - 2) + "╯",
            "dim",
        )

    def _draw_footer(self, y: int, width: int) -> None:
        output = self._display_path(str(self.output_dir))
        quality = (
            "best video/audio"
            if self.download_mode == DEFAULT_MODE
            else MODES.get(self.download_mode, MODES[DEFAULT_MODE]).label
        )
        left = f"out {output} · {quality}"
        right = "/ commands · ? help · ^C quit"
        right_width = display_width(right)
        available = max(1, width - right_width - 4)
        left = fit_text(left, available, tail=True)
        self._add(y, 1, left, "dim")
        self._add(y, max(2, width - right_width - 2), right, "dim")

    def _draw_editor(self, height: int, width: int) -> None:
        title = (
            "COOKIE EDITOR"
            if self.editor_kind == "cookie"
            else "YT-DLP ARGUMENTS"
        )
        self._draw_header(width)
        self._add(0, max(20, width // 2 - display_width(title) // 2), title, "text")
        self._add(2, 1, "FILE", "dim")
        self._add(
            2, 9, fit_text(str(self.editor_path), max(1, width - 10)), "text"
        )
        self._add(
            3,
            1,
            fit_text(
                "Ctrl+S save   Esc back   arrows move   Ctrl+V paste"
                + ("   * unsaved" if self.editor_dirty else ""),
                max(1, width - 2),
            ),
            "text" if self.editor_dirty else "dim",
        )
        body_top = 5
        body_bottom = height - 3
        body_height = max(1, body_bottom - body_top)
        if self.editor_row < self.editor_scroll:
            self.editor_scroll = self.editor_row
        elif self.editor_row >= self.editor_scroll + body_height:
            self.editor_scroll = self.editor_row - body_height + 1
        number_width = max(3, len(str(len(self.editor_lines))))
        for index in range(body_height):
            line_index = self.editor_scroll + index
            if line_index >= len(self.editor_lines):
                break
            text = self.editor_lines[line_index]
            active = line_index == self.editor_row
            line_width = max(1, width - number_width - 2)
            visible_line, _ = self._view_around_cursor(
                text,
                self.editor_col if active else 0,
                line_width,
            )
            self._add(
                body_top + index,
                0,
                f"{line_index + 1:>{number_width}} ",
                "text" if active else "dim",
            )
            self._add(
                body_top + index,
                number_width + 1,
                visible_line,
                "text" if active else "dim",
            )
            if active:
                _, cursor_cell = self._view_around_cursor(
                    text, self.editor_col, line_width
                )
                cursor_char = (
                    text[self.editor_col]
                    if self.editor_col < len(text)
                    else " "
                )
                self._add(
                    body_top + index,
                    number_width + 1 + cursor_cell,
                    cursor_char,
                    "text",
                    reverse=True,
                )
        self._add(
            height - 2,
            1,
            fit_text(self.editor_status, max(1, width - 2)),
            (
                "error"
                if "failed" in self.editor_status.lower()
                else "dim"
            ),
        )

    def _position_cursor(self, height: int, width: int) -> None:
        if self.mode == "editor":
            try:
                curses.curs_set(1)
            except curses.error:
                pass
            self._clamp_editor_cursor()
            body_top = 5
            body_bottom = height - 3
            body_height = max(1, body_bottom - body_top)
            if self.editor_row < self.editor_scroll:
                self.editor_scroll = self.editor_row
            elif self.editor_row >= self.editor_scroll + body_height:
                self.editor_scroll = self.editor_row - body_height + 1
            number_width = max(3, len(str(len(self.editor_lines))))
            cursor_y = body_top + self.editor_row - self.editor_scroll
            line = self.editor_lines[self.editor_row]
            line_width = max(1, width - number_width - 2)
            _, cursor_cell = self._view_around_cursor(
                line, self.editor_col, line_width
            )
            cursor_x = min(width - 2, number_width + 1 + cursor_cell)
            self._move_cursor(cursor_y, cursor_x, width)
            return
        if (
            self.focus == "queue"
            or self.help_visible
            or self.log_visible
            or self.sessions_visible
        ):
            try:
                curses.curs_set(0)
            except curses.error:
                pass
            return
        value = self.composer
        label = (
            "COMMAND"
            if value.startswith("/")
            else "ACTION"
            if value.startswith("!")
            else "URL"
        )
        prefix = f"> [{label}] "
        prefix_width = display_width(prefix)
        available = max(1, width - prefix_width - 3)
        _, cursor_cell = self._view_around_cursor(
            value,
            self.composer_cursor,
            available,
        )
        cursor_x = min(width - 2, 2 + prefix_width + cursor_cell)
        self._move_cursor(height - 3, cursor_x, width)

    def _draw_help(self, height: int, width: int) -> None:
        lines = [
            "dler command reference",
            "",
            "Paste a URL and press Enter to download",
            "!cookie: Cookie editor   !setup: yt-dlp arguments",
            "",
            *[
                f"{name:<12} {description}"
                for name, description in SLASH_COMMANDS.items()
            ],
            "",
            "Tab: queue · ↑↓ select · p play · s stop · d delete · r retry",
            "Ctrl+Q quit · Up/Down history · /log shows status history",
        ]
        box_width = min(width - 4, 84)
        box_height = min(height - 2, len(lines) + 2)
        left = max(1, (width - box_width) // 2)
        top = max(1, (height - box_height) // 2)
        self._add(
            top,
            left,
            "╭" + "─" * (box_width - 2) + "╮",
            "dim",
        )
        for row in range(box_height):
            if row in {0, box_height - 1}:
                continue
            self._fill_row(top + row, width, "background")
            self._add(top + row, left, "│", "dim")
            self._add(top + row, left + 1, " " * (box_width - 2), "background")
            self._add(top + row, left + box_width - 1, "│", "dim")
        self._add(top, left + 2, " HELP · Esc close ", "text", bold=True)
        for index, line in enumerate(lines[: box_height - 2]):
            style = (
                "surface_accent"
                if line.startswith(("/", "!"))
                else "text"
                if line.startswith("Ctrl+")
                else "text"
            )
            self._add(
                top + 1 + index,
                left + 2,
                fit_text(line, max(1, box_width - 4)),
                style,
            )
        self._add(
            top + box_height - 1,
            left,
            "╰" + "─" * (box_width - 2) + "╯",
            "dim",
        )

    def _draw_sessions(self, height: int, width: int) -> None:
        total = len(self.sessions)
        if total == 0:
            return
        visible_cap = max(1, min(12, height - 6))
        visible = min(visible_cap, total)
        start = 0
        if total > visible:
            start = min(
                max(0, self.session_index - visible + 1), total - visible
            )
        box_width = min(width - 4, 88)
        box_height = visible + 2
        left = max(1, (width - box_width) // 2)
        top = max(1, (height - box_height) // 2)
        self._add(top, left, "╭" + "─" * (box_width - 2) + "╮", "dim")
        for row in range(1, box_height - 1):
            self._fill_row(top + row, width, "background")
            self._add(top + row, left, "│", "dim")
            self._add(top + row, left + 1, " " * (box_width - 2), "background")
            self._add(top + row, left + box_width - 1, "│", "dim")
        self._add(
            top,
            left + 2,
            " RESUME · Enter open · ↑↓ select · Esc close ",
            "text",
            bold=True,
        )
        if total > visible:
            position = f" {start + 1}-{start + visible}/{total} "
            self._add(
                top,
                max(2, left + box_width - display_width(position) - 2),
                position,
                "dim",
            )
        label_width = max(12, box_width // 2 - 4)
        for offset in range(visible):
            index = start + offset
            session = self.sessions[index]
            total_tasks, finished = session_task_counts(session)
            unfinished = total_tasks - finished
            selected = index == self.session_index
            row_y = top + 1 + offset
            self._fill_row(row_y, width, "background")
            self._add(
                row_y,
                left,
                " " * box_width,
                "selection" if selected else "background",
            )
            self._add(row_y, left, "│", "dim")
            if selected:
                self._add(row_y, left, "▌", "selection_accent")
            self._add(
                row_y,
                left + 2,
                f"{index + 1:>2}.",
                "selection_dim" if selected else "dim",
            )
            self._add(
                row_y,
                left + 6,
                fit_text(session_label(session), label_width),
                "selection" if selected else "text",
                bold=True,
            )
            stats = f"{total_tasks} item(s) · {unfinished} unfinished"
            self._add(
                row_y,
                left + 8 + label_width,
                fit_text(
                    stats,
                    max(1, box_width - label_width - 11),
                ),
                "selection" if selected else "muted",
            )
            self._add(row_y, left + box_width - 1, "│", "dim")
        self._add(
            top + box_height - 1,
            left,
            "╰" + "─" * (box_width - 2) + "╯",
            "dim",
        )

    def _draw_log(self, height: int, width: int) -> None:
        box_width = min(width - 4, 94)
        box_height = min(height - 4, 20)
        left = max(1, (width - box_width) // 2)
        top = max(1, (height - box_height) // 2)
        text_width = max(1, box_width - 6)
        lines: list[tuple[str, str, str]] = []
        for message, style in self.messages:
            first = True
            for raw_line in message.splitlines() or [message]:
                for wrapped in wrap_text(raw_line, text_width):
                    marker = (
                        "✕"
                        if style == "error"
                        else "✓"
                        if style == "success"
                        else "·"
                    )
                    lines.append(
                        (marker if first else " ", wrapped, style)
                    )
                    first = False
        visible = max(1, box_height - 2)
        max_scroll = max(0, len(lines) - visible)
        self.log_scroll = max(0, min(self.log_scroll, max_scroll))
        end = len(lines) - self.log_scroll
        start = max(0, end - visible)
        self._add(top, left, "╭" + "─" * (box_width - 2) + "╮", "dim")
        for row in range(1, box_height - 1):
            self._fill_row(top + row, width, "background")
            self._add(top + row, left, "│", "dim")
            self._add(top + row, left + 1, " " * (box_width - 2), "background")
            self._add(top + row, left + box_width - 1, "│", "dim")
        position = (
            f"{start + 1}-{end}/{len(lines)}" if lines else "0/0"
        )
        self._add(
            top,
            left + 2,
            fit_text(
                f" LOG {position} · wheel/PgUp older · Esc close ",
                box_width - 4,
            ),
            "text",
            bold=True,
        )
        for index, (marker, line, style) in enumerate(lines[start:end]):
            self._add(
                top + 1 + index,
                left + 2,
                marker,
                "error" if style == "error" else "success" if style == "success" else "dim",
            )
            self._add(
                top + 1 + index,
                left + 4,
                line,
                "error" if style == "error" else "text",
            )
        self._add(
            top + box_height - 1,
            left,
            "╰" + "─" * (box_width - 2) + "╯",
            "dim",
        )

    def _fill_row(self, y: int, width: int, style: str) -> None:
        self._add(y, 0, " " * width, style)

    def _move_cursor(self, y: int, x: int, width: int) -> None:
        try:
            terminal_height, terminal_width = self.screen.getmaxyx()
            actual_x = self._origin_x + min(max(0, width - 1), max(0, x))
            actual_x = min(terminal_width - 1, actual_x)
            self.screen.move(min(terminal_height - 1, y), actual_x)
        except curses.error:
            pass

    def _add(
        self,
        y: int,
        x: int,
        text: str,
        style: str = "text",
        *,
        bold: bool = False,
        reverse: bool = False,
    ) -> None:
        height, terminal_width = self.screen.getmaxyx()
        actual_x = self._origin_x + x
        if (
            y < 0
            or y >= height
            or x < 0
            or x >= self._content_width
            or actual_x >= terminal_width
        ):
            return
        available_cells = min(
            self._content_width - x,
            terminal_width - actual_x - (1 if y == height - 1 else 0),
        )
        clipped = slice_cells(text, max(0, available_cells))
        if not clipped:
            return
        attr = self.colors.get(style, 0)
        if bold:
            attr |= curses.A_BOLD
        if reverse:
            attr |= curses.A_REVERSE
        try:
            self.screen.addnstr(
                y,
                actual_x,
                clipped,
                len(clipped),
                attr,
            )
        except curses.error:
            pass


def probe_terminal_background(timeout: float = 0.2) -> Rgb | None:
    override = parse_hex_color(os.environ.get("DLER_TERMINAL_BACKGROUND"))
    if override is not None:
        return override
    try:
        input_fd = sys.stdin.fileno()
        output_fd = sys.stdout.fileno()
        original = termios.tcgetattr(input_fd)
        probe = original.copy()
        probe[3] &= ~(termios.ICANON | termios.ECHO)
        probe[6][termios.VMIN] = 0
        probe[6][termios.VTIME] = 0
        termios.tcsetattr(input_fd, termios.TCSANOW, probe)
    except (OSError, ValueError, termios.error):
        return terminal_background()
    data = bytearray()
    try:
        os.write(output_fd, b"\x1b]11;?\x07")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            wait = max(0.0, deadline - time.monotonic())
            readable = select.select([input_fd], [], [], wait)[0]
            if not readable:
                break
            chunk = os.read(input_fd, 4096)
            if not chunk:
                break
            data.extend(chunk)
    except OSError:
        pass
    finally:
        try:
            termios.tcsetattr(input_fd, termios.TCSANOW, original)
        except termios.error:
            pass
    return parse_osc_background(bytes(data)) or terminal_background()


def run_tui(
    *,
    initial_url: str = "",
    cookie_path: str | None = None,
    output_dir: Path | None = None,
) -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise DlerError(
            "The TUI requires an interactive terminal. "
            "Use `dler info <url>` or `dler download <url>` in scripts.",
            "not_a_terminal",
        )

    config = load_config()
    startup_messages: list[str] = []
    configured_cookie = cookie_path
    if configured_cookie is None:
        configured_cookie = os.environ.get("DLER_COOKIE") or config.get("cookie")
    try:
        resolved_cookie = resolve_cookie(configured_cookie, config)
    except DlerError as error:
        resolved_cookie = (
            str(Path(configured_cookie).expanduser()) if configured_cookie else None
        )
        startup_messages.append(str(error))
    resolved_output = resolve_output_dir(str(output_dir) if output_dir else None, config)
    detected_background = probe_terminal_background()
    browser_cookie = None
    if resolved_cookie is None:
        try:
            browser_cookie = detect_default_browser(config)
        except Exception:
            browser_cookie = None

    def main(screen: curses.window) -> int:
        interface = DlerTUI(
            screen,
            initial_url=initial_url,
            cookie_path=resolved_cookie,
            output_dir=resolved_output,
            browser_cookie=browser_cookie,
            terminal_background_rgb=detected_background,
            startup_messages=startup_messages,
        )
        return interface.run()

    try:
        return curses.wrapper(main)
    except KeyboardInterrupt:
        return 130
