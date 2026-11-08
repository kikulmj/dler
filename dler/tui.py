from __future__ import annotations

import curses
import json
import locale
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from . import __version__
from .core import (
    DlerError,
    DownloadManager,
    MediaInfo,
    atomic_write_text,
    complete_path,
    cookie_summary,
    default_cookie_path,
    doctor_checks,
    ensure_ytdlp_config,
    fetch_info,
    guess_download_kind,
    inspect_cookie_text,
    load_config,
    normalize_url,
    parse_ytdlp_args_text,
    path_suggestions,
    prepare_cookie_file,
    progress_bar,
    read_url_file,
    read_ytdlp_args,
    resolve_cookie,
    resolve_output_dir,
    save_config,
    shorten_url,
    ytdlp_config_path,
)


SLASH_COMMANDS = {
    "/url": "download URL using the best automatic quality",
    "/cookie": "set cookie file path or clear",
    "/output": "set download directory",
    "/import": "queue URLs from a text file",
    "/video": "download best video + best audio",
    "/audio": "download best audio as MP3 quality 0",
    "/play": "play current/argument URL with mpv",
    "/start": "start pending queue items",
    "/clear": "clear finished queue items",
    "/cancel": "cancel selected or indexed task",
    "/retry": "retry selected or indexed task",
    "/select": "select a queue item by index",
    "/setup": "open yt-dlp setup editor",
    "/doctor": "check dependencies and paths",
    "/status": "show queue and configuration status",
    "/help": "show command help",
    "/quit": "quit dler",
}

BANG_COMMANDS = {
    "!c": "open the Cookie text editor",
    "!setup": "open the yt-dlp setup text editor",
}

COMMANDS_WITH_ARGUMENTS = {
    "/url",
    "/cookie",
    "/output",
    "/import",
    "/video",
    "/audio",
    "/play",
    "/cancel",
    "/retry",
    "/select",
}

PATH_COMMANDS = {"/cookie", "/output", "/import"}
URL_IN_TEXT_RE = re.compile(r"https?://[^\s)]+")


class DlerTUI:
    def __init__(
        self,
        screen: curses.window,
        *,
        initial_url: str = "",
        cookie_path: str | None = None,
        output_dir: Path,
        startup_messages: list[str] | None = None,
    ) -> None:
        self.screen = screen
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.url = initial_url.strip()
        self.info: MediaInfo | None = None
        self.cookie_path = cookie_path
        self.output_dir = output_dir
        self.loading = False
        self.fetch_url = ""
        self.mode = "main"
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
        self.spinner_index = 0
        self.help_visible = False
        self.seen_statuses: dict[str, str] = {}
        self.colors: dict[str, int] = {}
        self.config = load_config()

        try:
            self.extra_ytdlp_args = read_ytdlp_args()
        except DlerError as error:
            self.extra_ytdlp_args = []
            startup_messages = [*(startup_messages or []), f"Setup error: {error}"]

        self.manager = DownloadManager(
            output_dir=self.output_dir,
            cookie_path=self.cookie_path,
            extra_ytdlp_args=self.extra_ytdlp_args,
            on_change=lambda: self.events.put(("refresh", None)),
        )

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
            self._submit_prompt(self.url)
        self._log("Ready. Type a URL or /help. Use !c and !setup for editors.")

        while self.running:
            while True:
                try:
                    event, payload = self.events.get_nowait()
                except queue.Empty:
                    break
                if event == "info":
                    self.loading = False
                    if isinstance(payload, MediaInfo):
                        self.info = payload
                        self.manager.update_title(self.fetch_url, payload.title)
                        self._log(f"Loaded metadata: {payload.title}", "success")
                    else:
                        self._log(str(payload), "error")
            self._poll_tasks()
            self._render()
            self._handle_key()

        self.manager.close()
        curses.curs_set(1)
        return 0

    def _setup_terminal(self) -> None:
        curses.raw()
        curses.noecho()
        self.screen.keypad(True)
        self.screen.timeout(100)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        if curses.has_colors():
            curses.start_color()
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            extended = curses.COLORS >= 256
            curses.init_pair(1, 81 if extended else curses.COLOR_CYAN, background)
            curses.init_pair(2, 114 if extended else curses.COLOR_GREEN, background)
            curses.init_pair(3, 221 if extended else curses.COLOR_YELLOW, background)
            curses.init_pair(4, 203 if extended else curses.COLOR_RED, background)
            curses.init_pair(5, 252 if extended else curses.COLOR_WHITE, background)
            curses.init_pair(6, 177 if extended else curses.COLOR_MAGENTA, background)
            curses.init_pair(7, 111 if extended else curses.COLOR_BLUE, background)
            if extended:
                curses.init_pair(8, 245, background)
                curses.init_pair(9, 252, 235)
                curses.init_pair(10, 252, 235)
                curses.init_pair(11, 177, 235)
                curses.init_pair(12, 221, 235)
                curses.init_pair(13, 81, 235)
                curses.init_pair(14, 81, 235)
                curses.init_pair(15, 252, 238)
            self.colors = {
                "accent": curses.color_pair(1),
                "info": curses.color_pair(7),
                "success": curses.color_pair(2),
                "warning": curses.color_pair(3),
                "error": curses.color_pair(4),
                "text": curses.color_pair(5),
                "command": curses.color_pair(6),
                "muted": curses.color_pair(8) if extended else curses.color_pair(5),
                "dim": curses.color_pair(8) if extended else curses.color_pair(5),
                "surface": (
                    curses.color_pair(9) if extended else curses.A_REVERSE
                ),
                "header": (
                    curses.color_pair(10) if extended else curses.color_pair(1)
                    | curses.A_REVERSE
                ),
                "chip_url": (
                    curses.color_pair(13) if extended else curses.color_pair(1)
                    | curses.A_REVERSE
                ),
                "chip_command": (
                    curses.color_pair(11) if extended else curses.color_pair(6)
                    | curses.A_REVERSE
                ),
                "chip_action": (
                    curses.color_pair(12) if extended else curses.color_pair(3)
                    | curses.A_REVERSE
                ),
                "surface_accent": (
                    curses.color_pair(14) if extended else curses.color_pair(1)
                ),
                "selection": (
                    curses.color_pair(15) if extended else curses.color_pair(5)
                    | curses.A_REVERSE
                ),
            }

    def _handle_key(self) -> None:
        try:
            key = self.screen.get_wch()
        except curses.error:
            return
        if key == curses.KEY_RESIZE:
            return
        if self.help_visible:
            self.help_visible = False
            return
        if self.mode == "editor":
            self._handle_editor_key(key)
        else:
            self._handle_composer_key(key)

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
            self.history_index = len(self.history)
            self._reset_palette()
            return
        if key == "\x16":
            self._insert_composer(self._paste_clipboard())
            return
        if key == "\x15":
            self.composer = ""
            self.composer_cursor = 0
            self._reset_palette()
            return
        if key == "\x17":
            before = self.composer[: self.composer_cursor].rstrip()
            cut = before.rfind(" ") + 1
            self.composer = before[:cut] + self.composer[self.composer_cursor :]
            self.composer_cursor = cut
            self._reset_palette()
            return
        if key == "\t":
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
            entries = self._palette_entries()
            if entries:
                self.palette_index = max(0, self.palette_index - 1)
                self.palette_navigated = True
            elif self.history:
                self.history_index = max(0, self.history_index - 1)
                self.composer = self.history[self.history_index]
                self.composer_cursor = len(self.composer)
            return
        if key in {curses.KEY_DOWN}:
            entries = self._palette_entries()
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
                self._reset_palette()
            return
        if key == curses.KEY_DC:
            self.composer = (
                self.composer[: self.composer_cursor]
                + self.composer[self.composer_cursor + 1 :]
            )
            self._reset_palette()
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
        self._reset_palette()

    def _palette_entries(self) -> list[tuple[str, str, str]]:
        value = self.composer.strip()
        if " " in value or "\t" in value:
            command, _, argument = value.partition(" ")
            if command not in PATH_COMMANDS:
                return []
            suggestions = path_suggestions(
                argument,
                directories_only=command == "/output",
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

    def _display_path(self, value: str) -> str:
        home = str(Path.home())
        return "~" + value[len(home) :] if value.startswith(home + os.sep) else value

    def _reset_palette(self) -> None:
        self.palette_index = 0
        self.palette_navigated = False

    def _accept_palette(self, *, execute_exact: bool) -> bool:
        entries = self._palette_entries()
        if not entries:
            return False
        self.palette_index = min(self.palette_index, len(entries) - 1)
        _, _, insertion = entries[self.palette_index]
        current = self.composer.strip()
        command, _, argument = current.partition(" ")
        is_path_palette = " " in current and command in PATH_COMMANDS
        if execute_exact and is_path_palette and not self.palette_navigated:
            return False
        if current == insertion:
            return not execute_exact
        self.composer = insertion
        self.composer_cursor = len(self.composer)
        self._reset_palette()
        return True

    def _complete_composer(self) -> None:
        value = self.composer
        if not value.startswith("/"):
            return
        if " " not in value:
            matches = [name for name in SLASH_COMMANDS if name.startswith(value)]
            if len(matches) == 1:
                self.composer = matches[0] + " "
                self.composer_cursor = len(self.composer)
            elif matches:
                common = os.path.commonprefix(matches)
                if common:
                    self.composer = common
                    self.composer_cursor = len(common)
            return
        command, _, argument = value.partition(" ")
        if command in {"/cookie", "/output", "/import"}:
            completed = complete_path(
                argument,
                directories_only=command == "/output",
            )
            self.composer = f"{command} {completed}"
            self.composer_cursor = len(self.composer)

    def _submit_prompt(self, text: str) -> None:
        value = text.strip()
        self.composer = ""
        self.composer_cursor = 0
        self.history_index = len(self.history)
        if not value:
            return
        if not self.history or self.history[-1] != value:
            self.history.append(value)
        self.history_index = len(self.history)

        lower = value.lower()
        if lower == "!c":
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
        elif command in {"/video", "/audio"}:
            source = argument or self.url
            if not source:
                self._log("Load a URL or pass one to the command", "warning")
            else:
                self._start_download(
                    source,
                    kind="audio" if command == "/audio" else "video",
                    fetch_metadata=False,
                )
        elif command == "/play":
            self.url = argument or self.url
            self._play(self.url)
        elif command == "/start":
            count = self.manager.start_all()
            self._log(f"Started {count} pending download(s)")
        elif command == "/clear":
            removed = self.manager.clear_finished()
            self._log(f"Cleared {removed} finished download(s)")
        elif command in {"/cancel", "/retry"}:
            task = self._task_from_argument(arguments)
            if task is None:
                self._log("No matching queue item", "warning")
            elif command == "/cancel":
                self.manager.cancel(str(task["id"]))
                self._log(f"Cancelling {task['title']}")
            else:
                self.manager.retry(str(task["id"]))
                self._log(f"Retrying {task['title']}")
        elif command == "/select":
            self._select_task(argument)
        elif command == "/setup":
            self._open_setup_editor()
        elif command == "/doctor":
            self._show_doctor()
        elif command == "/status":
            self._show_status()
        elif command in {"/help", "/h"}:
            self.help_visible = True
        elif command in {"/quit", "/q"}:
            self._request_quit()
        else:
            self._log(f"Unknown command: {command}", "error")

    def _start_download(
        self,
        source: str,
        *,
        kind: str | None = None,
        fetch_metadata: bool = True,
    ) -> None:
        try:
            url = normalize_url(source)
        except DlerError as error:
            self._log(str(error), "error")
            return
        usable_cookie = self._usable_cookie()
        self.manager.set_cookie(usable_cookie)
        selected_kind = kind or guess_download_kind(url)
        self.manager.download(url, url, selected_kind)
        self.url = url
        self.info = None
        self.selected = max(0, len(self.manager.snapshot()) - 1)
        self._log(f"Started {selected_kind} download: {url}", "success")
        if fetch_metadata:
            self._start_fetch(url, usable_cookie)

    def _usable_cookie(self) -> str | None:
        if not self.cookie_path:
            return None
        try:
            prepare_cookie_file(self.cookie_path)
        except DlerError as error:
            self._log(
                f"Cookie error: {error}. Continuing without cookies; "
                "use /cookie PATH or !c to fix it.",
                "warning",
            )
            return None
        return self.cookie_path

    def _start_fetch(self, value: str, cookie_path: str | None) -> None:
        if self.loading:
            return
        self.loading = True
        self.fetch_url = value

        def worker() -> None:
            try:
                info = fetch_info(
                    value,
                    cookie_path=cookie_path,
                    extra_ytdlp_args=self.extra_ytdlp_args,
                )
            except DlerError as error:
                self.events.put(("info", str(error)))
            except Exception as error:
                self.events.put(("info", f"Unexpected metadata error: {error}"))
            else:
                self.events.put(("info", info))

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
        self._log(f"Cookie configured: {summary}", "success")

    def _clear_cookie(self) -> None:
        self.cookie_path = None
        self.manager.set_cookie(None)
        save_config({"cookie": ""})
        self._log("Cookie cleared")

    def _configure_output(self, value: str) -> None:
        try:
            output = resolve_output_dir(value, {})
        except DlerError as error:
            self._log(str(error), "error")
            return
        self.output_dir = output
        self.manager.bind_output(output)
        save_config({"download_dir": str(output)})
        self._log(f"Download directory: {output}", "success")

    def _import_url_file(self, path: Path) -> None:
        try:
            urls = read_url_file(path)
        except DlerError as error:
            self._log(str(error), "error")
            return
        self.manager.set_cookie(self._usable_cookie())
        for url in urls:
            self.manager.add(url, url, guess_download_kind(url))
        self.manager.start_all()
        self.url = urls[0]
        self.info = None
        self._log(
            f"Imported {len(urls)} URL(s) from {path.name}; downloads started",
            "success",
        )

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
        command.append(source)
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
                        error_text += " | Use /cookie PATH or !c to update the Cookie file."
                    self._log(f"Download failed: {error_text}", "error")
            self.seen_statuses[task_id] = status
        for task_id in list(self.seen_statuses):
            if task_id not in current_ids:
                self.seen_statuses.pop(task_id, None)

    def _task_from_argument(self, arguments: list[str]) -> dict[str, Any] | None:
        tasks = self.manager.snapshot()
        if not tasks:
            return None
        if arguments:
            value = arguments[0]
            for task in tasks:
                if str(task["id"]).startswith(value):
                    return task
            if value.isdigit():
                index = int(value) - 1
                if 0 <= index < len(tasks):
                    return tasks[index]
            return None
        return tasks[min(self.selected, len(tasks) - 1)]

    def _select_task(self, value: str) -> None:
        tasks = self.manager.snapshot()
        if not value.isdigit():
            self._log("Usage: /select INDEX", "warning")
            return
        index = int(value) - 1
        if 0 <= index < len(tasks):
            self.selected = index
            self._log(f"Selected {index + 1}: {tasks[index]['title']}")
        else:
            self._log("Queue index out of range", "warning")

    def _show_doctor(self) -> None:
        checks = doctor_checks(
            output_dir=self.output_dir,
            cookie_path=self.cookie_path,
        )
        for check in checks:
            style = "success" if check["ok"] else "error"
            suffix = f" ({check['hint']})" if check["hint"] else ""
            self._log(f"{check['name']}: {check['value']}{suffix}", style)

    def _show_status(self) -> None:
        tasks = self.manager.snapshot()
        self._log(
            f"Queue {len(tasks)} · active {self.manager.active_count()} · "
            f"cookie {self.cookie_path or 'none'} · output {self.output_dir}"
        )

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
        path = ensure_ytdlp_config()
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as error:
            self._log(f"Could not read yt-dlp setup: {error}", "error")
            return
        self._open_editor("setup", path, content, cookie_json=False)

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
            f"Cookie editor · {path}"
            if kind == "cookie"
            else f"yt-dlp setup · {path}"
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
        replacement = [before + parts[0], *parts[1:-1], parts[-1] + after]
        self.editor_lines[self.editor_row : self.editor_row + 1] = replacement
        self.editor_row += len(replacement) - 1
        self.editor_col = len(parts[-1])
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
                    self.editor_lines = content.splitlines()
                atomic_write_text(self.editor_path, content, private=True)
                self.cookie_path = str(self.editor_path.resolve())
                self.manager.set_cookie(self.cookie_path)
                save_config({"cookie": self.cookie_path})
                self.editor_status = f"Saved {kind} · {count} cookies"
                self._log(
                    f"Cookie saved: {kind} · {count} cookies",
                    "success",
                )
            else:
                args = parse_ytdlp_args_text(content)
                atomic_write_text(self.editor_path, content)
                self.extra_ytdlp_args = args
                self.manager.set_extra_ytdlp_args(args)
                self.editor_status = f"Saved yt-dlp setup · {len(args)} arguments"
                self._log(
                    f"yt-dlp setup saved: {len(args)} arguments",
                    "success",
                )
        except (DlerError, json.JSONDecodeError, OSError) as error:
            self.editor_status = f"Save failed: {error}"
            self._log(f"Editor save failed: {error}", "error")
            self.editor_exit_armed = False
            return
        self.editor_dirty = False
        self.editor_exit_armed = False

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
        compact = URL_IN_TEXT_RE.sub(
            lambda match: shorten_url(match.group(0), 64),
            str(message),
        )
        normalized = " ".join(compact.split())
        if normalized:
            self.messages.append((normalized, style))

    def _render(self) -> None:
        height, width = self.screen.getmaxyx()
        self.screen.erase()
        if height < 24 or width < 70:
            self._add(
                0,
                0,
                "Terminal is too small. Resize to at least 70x24.",
                "warning",
            )
            self.screen.refresh()
            return
        self.spinner_index = int(time.monotonic() * 4) % 4
        if self.mode == "editor":
            self._draw_editor(height, width)
        else:
            self._draw_main(height, width)
            if self._palette_entries():
                self._draw_palette(height, width)
        if self.help_visible:
            self._draw_help(height, width)
        self._position_cursor(height, width)
        self.screen.refresh()

    def _draw_main(self, height: int, width: int) -> None:
        self._draw_header(width, "MAIN")
        self._draw_context(width)
        self._draw_info(6, width)
        self._draw_status(9, 15, width)
        queue_bottom = height - 5
        self._draw_queue(17, queue_bottom, width)
        self._draw_composer(height, width)

    def _draw_header(self, width: int, mode: str) -> None:
        title = f" dler {__version__} "
        active = self.manager.active_count()
        state = f" [{mode}] " + (f"{active} active " if active else "idle ")
        self._fill_row(0, width, "surface")
        self._add(0, 0, title, "surface_accent", bold=True)
        self._add(0, max(0, width - len(state)), state, "muted")

    def _draw_context(self, width: int) -> None:
        for y in (2, 3, 4):
            self._fill_row(y, width, "surface")
        self._add(2, 1, " URL ", "chip_url", bold=True)
        self._add(
            2,
            8,
            shorten_url(self.url, max(28, width - 10)) if self.url else "(none)",
            "surface" if self.url else "muted",
        )
        self._add(3, 1, " Cookie ", "chip_action", bold=True)
        self._add(
            3,
            10,
            self.cookie_path or "(none)",
            "surface" if self.cookie_path else "muted",
        )
        self._add(4, 1, " Output ", "chip_command", bold=True)
        self._add(4, 10, str(self.output_dir), "surface")

    def _draw_info(self, y: int, width: int) -> None:
        if self.loading:
            spinner = "|/-\\"[self.spinner_index]
            self._add(y, 0, f"{spinner} Reading metadata...", "warning")
            return
        if not self.info:
            self._add(y, 0, "No metadata loaded", "dim")
            return
        self._add(y, 0, self.info.title, "text", bold=True)
        details = []
        for value in (
            self.info.uploader,
            self.info.duration,
            f"{self.info.format_count} formats" if self.info.format_count else "",
            self.info.extractor,
        ):
            if value and value not in details:
                details.append(value)
        self._add(y + 1, 0, "  ·  ".join(details) or "Metadata loaded", "dim")

    def _draw_status(self, top: int, bottom: int, width: int) -> None:
        self._fill_row(top - 1, width, "surface")
        self._add(top - 1, 1, " STATUS ", "chip_command", bold=True)
        available = max(1, bottom - top + 1)
        lines: list[tuple[str, str]] = []
        for message, style in reversed(self.messages):
            wrapped = textwrap.wrap(message, width=max(10, width - 4)) or [""]
            for part in wrapped:
                lines.append((part, style))
                if len(lines) >= available:
                    break
            if len(lines) >= available:
                break
        for index in range(available):
            if index < len(lines):
                text, style = lines[index]
                marker = {
                    "error": "✕",
                    "warning": "!",
                    "success": "✓",
                    "command": "›",
                }.get(style, "•")
                self._add(top + index, 1, marker, style, bold=True)
                self._add(top + index, 3, text[: width - 3], style)

    def _draw_queue(self, top: int, bottom: int, width: int) -> None:
        tasks = self.manager.snapshot()
        self.selected = max(0, min(self.selected, max(0, len(tasks) - 1)))
        self._fill_row(top - 1, width, "surface")
        self._add(
            top - 1,
            1,
            f" DOWNLOADS  {len(tasks)} total  {self.manager.active_count()} active  "
            f"selected {self.selected + 1 if tasks else 0}",
            "chip_url",
            bold=True,
        )
        if not tasks:
            self._draw_empty_queue(top, bottom, width)
            return

        visible_count = max(1, (bottom - top - 1) // 2)
        start = max(
            0,
            min(
                self.selected - visible_count + 1,
                len(tasks) - visible_count,
            ),
        )
        for index, task in enumerate(tasks[start : start + visible_count]):
            absolute = start + index
            row = top + index * 2
            status = str(task["status"])
            progress = float(task["progress"])
            bar_width = max(5, min(16, width // 7))
            prefix = ">" if absolute == self.selected else " "
            title_width = max(8, width - bar_width - 13)
            raw_title = str(task["title"])
            displayed_title = (
                shorten_url(raw_title, max(24, title_width))
                if raw_title.startswith(("http://", "https://"))
                else raw_title
            )
            title = displayed_title[:title_width]
            if status == "error":
                style = "error"
            elif status == "completed":
                style = "success"
            elif status == "downloading":
                style = "accent"
            else:
                style = "warning"
            self._add(
                row,
                0,
                f"{prefix} [{progress_bar(progress, bar_width)}] "
                f"{progress:5.1f}%  {title}",
                "selection" if absolute == self.selected else style,
            )
            if status == "downloading":
                detail = (
                    f"  downloading  {task['speed'] or ''}  "
                    f"ETA {task['eta'] or '--'}"
                )
            elif status == "error":
                detail = f"  error: {task['error']}"
            elif status == "completed":
                detail = "  completed"
            else:
                detail = f"  {status} ({task['kind']})"
            self._add(
                row + 1,
                0,
                detail[:width],
                (
                    "error"
                    if status == "error"
                    else "success"
                    if status == "completed"
                    else "accent"
                    if status == "downloading"
                    else "dim"
                ),
            )

    def _draw_empty_queue(self, top: int, bottom: int, width: int) -> None:
        available = max(1, bottom - top)
        box_width = min(width - 4, 78)
        box_height = min(8, available)
        left = max(1, (width - box_width) // 2)
        card_top = top + max(0, (available - box_height) // 2)
        if box_height < 4:
            self._add(top, 2, "No downloads yet", "muted")
            return

        for row in range(box_height):
            self._add(card_top + row, left, " " * box_width, "text")
        self._add(
            card_top,
            left,
            "╭" + "─" * (box_width - 2) + "╮",
            "muted",
        )
        for row in range(1, box_height - 1):
            self._add(card_top + row, left, "│", "header")
            self._add(card_top + row, left + 1, " " * (box_width - 2), "surface")
            self._add(card_top + row, left + box_width - 1, "│", "header")
        self._add(
            card_top + box_height - 1,
            left,
            "╰" + "─" * (box_width - 2) + "╯",
            "muted",
        )

        center_left = left + max(2, (box_width - 34) // 2)
        self._add(card_top + 1, center_left, "No downloads yet", "surface_accent", bold=True)
        self._add(
            card_top + 2,
            center_left,
            "Type a URL and press Enter",
            "muted",
        )
        commands = [
            ("/import FILE", "import multiple URLs"),
            ("/output PATH", "change output directory"),
            ("!setup", "configure yt-dlp"),
        ]
        for index, (command, description) in enumerate(commands):
            row = card_top + 3 + index
            if row >= card_top + box_height - 1:
                break
            self._add(row, left + 3, f"{command:<14}", "surface_accent", bold=True)
            self._add(row, left + 18, description, "surface")

    def _draw_composer(self, height: int, width: int) -> None:
        top = height - 4
        box_width = max(4, width - 1)
        top_border = "╭" + "─" * (box_width - 2) + "╮"
        bottom_border = "╰" + "─" * (box_width - 2) + "╯"
        self._add(top, 0, top_border, "muted")
        value = self.composer
        label = (
            "COMMAND"
            if value.startswith("/")
            else "ACTION"
            if value.startswith("!")
            else "URL"
        )
        prefix = f"> [{label}] "
        inner_width = width - 4
        text = prefix + value
        if len(text) > inner_width:
            text = text[-inner_width:]
        self._fill_row(top + 1, width, "surface")
        self._add(top + 1, 0, "│", "muted")
        self._add(top + 1, 2, ">", "surface_accent", bold=True)
        self._add(top + 1, 3, " ", "surface")
        chip_style = (
            "chip_command"
            if label == "COMMAND"
            else "chip_action"
            if label == "ACTION"
            else "chip_url"
        )
        self._add(top + 1, 4, f"[{label}]", chip_style, bold=True)
        self._add(top + 1, 4 + len(label) + 2, " ", "surface")
        self._add(
            top + 1,
            2 + len(prefix),
            value[-inner_width:] if len(value) > inner_width else value,
            "surface_accent",
        )
        self._add(top + 1, width - 2, "│", "muted")
        self._add(top + 2, 0, bottom_border, "muted")
        self._draw_environment_hint(height - 1, width)

    def _draw_palette(self, height: int, width: int) -> None:
        entries = self._palette_entries()
        if not entries:
            return
        self.palette_index = min(self.palette_index, len(entries) - 1)
        box_width = min(width - 2, 94)
        available = max(3, height - 8)
        visible = min(len(entries), available)
        start = max(
            0,
            min(self.palette_index - visible + 1, len(entries) - visible),
        )
        box_height = visible + 2
        bottom = height - 5
        top = max(2, bottom - box_height + 1)
        for row in range(box_height):
            self._add(top + row, 0, " " * width, "text")
        self._add(
            top,
            0,
            "╭" + "─" * (box_width - 2) + "╮",
            "muted",
        )
        command_prefix, _, _ = self.composer.strip().partition(" ")
        if command_prefix in PATH_COMMANDS:
            palette_title = " PATH · Tab/↑↓ select "
        elif self.composer.strip().startswith("!"):
            palette_title = " EDITORS · Enter select "
        else:
            palette_title = " COMMANDS · Enter select "
        self._add(top, 2, palette_title, "header", bold=True)
        for row in range(visible):
            index = start + row
            display, description, _ = entries[index]
            selected = index == self.palette_index
            row_style = "selection" if selected else "surface"
            self._fill_row(top + 1 + row, width, "text")
            self._fill_row(top + 1 + row, box_width, row_style)
            self._add(
                top + 1 + row,
                0,
                "│",
                "muted",
            )
            self._add(
                top + 1 + row,
                2,
                display if len(display) <= 34 else "…" + display[-33:],
                "surface_accent" if not selected else "selection",
                bold=True,
            )
            self._add(
                top + 1 + row,
                38,
                description[: max(0, box_width - 40)],
                "selection" if selected else "surface",
            )
            self._add(top + 1 + row, box_width - 1, "│", "muted")
        self._add(
            top + box_height - 1,
            0,
            "╰" + "─" * (box_width - 2) + "╯",
            "muted",
        )

    def _draw_environment_hint(self, y: int, width: int) -> None:
        home = str(Path.home())
        output = str(self.output_dir)
        if output == home or output.startswith(home + os.sep):
            output = "~" + output[len(home) :]
        prefix = "out "
        quality = "best video/audio"
        separator = "   "
        available = max(
            1,
            width - len(prefix) - len(separator) - len(quality) - 2,
        )
        if len(output) > available:
            output = "…" + output[-(available - 1) :]
        self._add(y, 1, prefix, "muted")
        self._add(y, 1 + len(prefix), output, "info")
        quality_x = 1 + len(prefix) + len(output)
        self._add(y, quality_x, separator, "muted")
        self._add(y, quality_x + len(separator), quality, "success")

    def _draw_editor(self, height: int, width: int) -> None:
        title = "COOKIE EDITOR" if self.editor_kind == "cookie" else "YT-DLP SETUP"
        self._draw_header(width, title)
        self._fill_row(2, width, "surface")
        self._add(2, 1, "FILE ", "chip_url", bold=True)
        self._add(2, 6, str(self.editor_path), "surface")
        self._fill_row(3, width, "surface")
        self._add(
            3,
            1,
            "Ctrl+S save   Esc back   arrows move   Ctrl+V paste"
            + ("   * unsaved" if self.editor_dirty else ""),
            "warning" if self.editor_dirty else "muted",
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
            if active:
                self._fill_row(body_top + index, width, "surface")
            self._add(
                body_top + index,
                0,
                f"{line_index + 1:>{number_width}} ",
                "surface_accent" if active else "muted",
            )
            self._add(
                body_top + index,
                number_width + 1,
                text[: max(0, width - number_width - 2)],
                "surface" if active else "text",
            )
        self._fill_row(height - 3, width, "surface")
        self._fill_row(height - 2, width, "surface")
        self._add(
            height - 2,
            1,
            self.editor_status[: width - 1],
            (
                "error"
                if "failed" in self.editor_status.lower()
                else "surface_accent"
            ),
        )

    def _position_cursor(self, height: int, width: int) -> None:
        if self.mode == "editor":
            body_top = 5
            body_bottom = height - 3
            body_height = max(1, body_bottom - body_top)
            if self.editor_row < self.editor_scroll:
                self.editor_scroll = self.editor_row
            elif self.editor_row >= self.editor_scroll + body_height:
                self.editor_scroll = self.editor_row - body_height + 1
            number_width = max(3, len(str(len(self.editor_lines))))
            cursor_y = body_top + self.editor_row - self.editor_scroll
            cursor_x = number_width + 1 + self.editor_col
            self._move_cursor(cursor_y, cursor_x, width)
            return

        value = self.composer
        label = (
            "COMMAND"
            if value.startswith("/")
            else "ACTION"
            if value.startswith("!")
            else "URL"
        )
        prefix_length = len(f"> [{label}] ")
        inner_width = width - 4
        cursor_x = 2 + min(inner_width, prefix_length + self.composer_cursor)
        self._move_cursor(height - 3, cursor_x, width)

    def _draw_help(self, height: int, width: int) -> None:
        lines = [
            "dler command reference",
            "",
            "Type a URL and press Enter: download it",
            "!c: open Cookie editor     !setup: open yt-dlp setup editor",
            "",
            *[
                f"{name:<9} {description}"
                for name, description in SLASH_COMMANDS.items()
            ],
            "",
            "Ctrl+Q quit   Up/Down history   Tab completes paths/commands",
        ]
        box_width = min(width - 4, 84)
        box_height = min(height - 2, len(lines) + 2)
        left = max(1, (width - box_width) // 2)
        top = max(1, (height - box_height) // 2)
        for row in range(box_height):
            self._add(top + row, 0, " " * width, "text")
        self._add(
            top,
            left,
            "╭" + "─" * (box_width - 2) + "╮",
            "header",
        )
        for row in range(box_height):
            if row in {0, box_height - 1}:
                continue
            self._add(top + row, left, "│", "header")
            self._add(top + row, left + 1, " " * (box_width - 2), "surface")
            self._add(top + row, left + box_width - 1, "│", "header")
        for index, line in enumerate(lines[: box_height - 2]):
            style = (
                "surface_accent"
                if line.startswith(("/", "!"))
                else "warning"
                if line.startswith("Ctrl+")
                else "surface"
            )
            self._add(
                top + 1 + index,
                left + 2,
                line[: box_width - 4],
                style,
            )
        self._add(
            top + box_height - 1,
            left,
            "╰" + "─" * (box_width - 2) + "╯",
            "header",
        )

    def _fill_row(self, y: int, width: int, style: str) -> None:
        self._add(y, 0, " " * width, style)

    def _move_cursor(self, y: int, x: int, width: int) -> None:
        try:
            self.screen.move(y, min(width - 1, x))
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
        height, width = self.screen.getmaxyx()
        if y < 0 or y >= height or x >= width:
            return
        attr = self.colors.get(style, 0)
        if style == "dim":
            attr |= curses.A_DIM
        if bold:
            attr |= curses.A_BOLD
        if reverse:
            attr |= curses.A_REVERSE
        try:
            self.screen.addnstr(
                y,
                x,
                text,
                max(0, width - x - (1 if y == height - 1 else 0)),
                attr,
            )
        except curses.error:
            pass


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

    def main(screen: curses.window) -> int:
        interface = DlerTUI(
            screen,
            initial_url=initial_url,
            cookie_path=resolved_cookie,
            output_dir=resolved_output,
            startup_messages=startup_messages,
        )
        return interface.run()

    try:
        return curses.wrapper(main)
    except KeyboardInterrupt:
        return 130
