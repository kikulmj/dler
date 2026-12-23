from __future__ import annotations

import json
import hashlib
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from difflib import get_close_matches
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import unquote, urlparse, urlsplit


class DlerError(Exception):
    """An expected error that should be shown without a traceback."""

    def __init__(self, message: str, code: str = "dler_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MediaInfo:
    id: str
    title: str
    url: str
    uploader: str
    duration: str
    thumbnail: str
    extractor: str
    format_count: int
    size: str = ""

    @classmethod
    def from_ytdlp(cls, payload: dict[str, Any]) -> MediaInfo:
        duration = str(payload.get("duration_string") or "").strip()
        if not duration:
            seconds = payload.get("duration")
            if isinstance(seconds, (int, float)):
                duration = format_seconds(seconds)

        formats = payload.get("formats")
        size_bytes = payload.get("filesize") or payload.get("filesize_approx")
        if not isinstance(size_bytes, (int, float)) and isinstance(formats, list):
            size_bytes = 0
            for fmt in formats:
                if not isinstance(fmt, dict):
                    continue
                candidate = fmt.get("filesize") or fmt.get("filesize_approx")
                if isinstance(candidate, (int, float)):
                    size_bytes = max(size_bytes, candidate)
        size = (
            format_size(size_bytes)
            if isinstance(size_bytes, (int, float)) and size_bytes > 0
            else ""
        )
        return cls(
            id=str(payload.get("id") or ""),
            title=str(payload.get("title") or "Untitled"),
            url=str(payload.get("webpage_url") or payload.get("original_url") or ""),
            uploader=str(
                payload.get("uploader")
                or payload.get("channel")
                or payload.get("extractor_key")
                or ""
            ),
            duration=duration,
            thumbnail=str(payload.get("thumbnail") or ""),
            extractor=str(payload.get("extractor_key") or payload.get("extractor") or ""),
            format_count=len(formats) if isinstance(formats, list) else 0,
            size=size,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "uploader": self.uploader,
            "duration": self.duration,
            "thumbnail": self.thumbnail,
            "extractor": self.extractor,
            "format_count": self.format_count,
            "size": self.size,
        }


@dataclass
class DownloadTask:
    id: str
    url: str
    title: str
    kind: str
    status: str = "pending"
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    size: str = ""
    error: str = ""
    format_selector: str = ""
    audio_quality: str = "0"
    started_at: float | None = None
    finished_at: float | None = None
    process: subprocess.Popen[str] | None = field(default=None, repr=False)
    output_tail: deque[str] = field(default_factory=lambda: deque(maxlen=20), repr=False)
    cancel_requested: bool = field(default=False, repr=False)
    pause_requested: bool = field(default=False, repr=False)
    resume_status: str = field(default="", repr=False)
    remove_requested: bool = field(default=False, repr=False)
    interrupted: bool = field(default=False, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "title": self.title,
            "kind": self.kind,
            "status": self.status,
            "progress": self.progress,
            "speed": self.speed,
            "eta": self.eta,
            "size": self.size,
            "error": self.error,
            "format_selector": self.format_selector,
            "audio_quality": self.audio_quality,
        }


_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PROGRESS_RE = re.compile(r"\[download\]\s+(?P<progress>[\d.]+)%")
_SPEED_RE = re.compile(r"\bat\s+(?P<speed>[\w./]+)")
_ETA_RE = re.compile(r"\bETA\s+(?P<eta>[\d:]+)")
_SIZE_RE = re.compile(
    r"\bof\s+(?:~\s*)?(?P<size>\d+(?:\.\d+)?\s*[KMGTPE]?i?B)\b",
    re.IGNORECASE,
)
_DESTINATION_RE = re.compile(r"^\[download\] Destination:\s+(?P<path>.+)$")
_MERGE_RE = re.compile(r'^\[Merger\] Merging formats into "(?P<path>.+)"$')
_ALREADY_DOWNLOADED_RE = re.compile(
    r"^\[download\] (?P<path>.+?) has already been downloaded"
)
_EXTRACT_AUDIO_RE = re.compile(r"^\[ExtractAudio\] Destination:\s+(?P<path>.+)$")
_DESTINATION_PATTERNS = (
    _EXTRACT_AUDIO_RE,
    _MERGE_RE,
    _DESTINATION_RE,
    _ALREADY_DOWNLOADED_RE,
)


def parse_destination_line(line: str) -> str:
    """Return the output path a yt-dlp log line points at, or "".

    Later lines win for callers that keep the last non-empty result, so an
    [ExtractAudio] destination replaces the intermediate download path.
    """
    clean_line = _ANSI_RE.sub("", line).strip()
    for pattern in _DESTINATION_PATTERNS:
        match = pattern.match(clean_line)
        if match:
            return match.group("path").strip().strip('"')
    return ""
_AUDIO_EXTENSIONS = {
    ".aac",
    ".flac",
    ".m4a",
    ".mp3",
    ".oga",
    ".ogg",
    ".opus",
    ".wav",
    ".wma",
}


def now() -> float:
    return time.monotonic()


def format_seconds(value: float) -> str:
    total = max(0, int(value))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def format_size(size_bytes: int | float) -> str:
    value = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(value)}B"
            return f"{value:.2f}{unit}"
        value /= 1024
    return f"{value:.2f}TiB"


def _path_size(path: str) -> str:
    if not path:
        return ""
    try:
        size = os.path.getsize(path)
    except OSError:
        return ""
    return format_size(size) if size > 0 else ""


_BLOCK_PARTIALS = ["", "▏", "▎", "▍", "▌", "▋", "▊", "▉"]


def progress_bar(progress: float, width: int) -> str:
    width = max(1, width)
    cells = max(0.0, min(100.0, progress)) * width / 100
    full = int(cells)
    partial = _BLOCK_PARTIALS[int((cells - full) * 8)]
    if full + len(partial) > width:
        partial = ""
    return "█" * full + partial + "░" * (width - full - len(partial))


def parse_progress_details(line: str) -> tuple[float, str, str, str] | None:
    clean_line = _ANSI_RE.sub("", line)
    match = _PROGRESS_RE.search(clean_line)
    if not match:
        return None
    try:
        progress = float(match.group("progress"))
    except ValueError:
        return None
    speed_match = _SPEED_RE.search(clean_line)
    eta_match = _ETA_RE.search(clean_line)
    size_match = _SIZE_RE.search(clean_line)
    return (
        progress,
        speed_match.group("speed") if speed_match else "",
        eta_match.group("eta") if eta_match else "",
        size_match.group("size").replace(" ", "") if size_match else "",
    )


def parse_progress(line: str) -> tuple[float, str, str] | None:
    """Parse the legacy progress tuple while detailed callers can read size."""
    parsed = parse_progress_details(line)
    return parsed[:3] if parsed else None


def normalize_url(url: str) -> str:
    value = url.strip()
    if not value:
        raise DlerError("Enter a video URL", "invalid_url")
    return value


def shorten_url(url: str, max_length: int = 72) -> str:
    if len(url) <= max_length:
        return url
    decoded = unquote(url)
    parsed = urlsplit(decoded)
    filename = Path(parsed.path).name
    host = parsed.netloc
    if host and filename:
        prefix = f"{host}/…/"
        available = max(8, max_length - len(prefix))
        if len(filename) > available:
            filename = "…" + filename[-(available - 1) :]
        return prefix + filename
    if len(decoded) <= max_length:
        return decoded
    head = max(8, max_length // 2 - 1)
    tail = max(8, max_length - head - 1)
    return decoded[:head] + "…" + decoded[-tail:]


def guess_download_kind(url: str) -> str:
    path = unquote(urlparse(url).path).lower()
    return "audio" if Path(path).suffix in _AUDIO_EXTENSIONS else "video"


@dataclass(frozen=True)
class ModeSpec:
    kind: str
    label: str
    description: str
    format_selector: str = ""
    audio_quality: str = "0"

    @property
    def audio(self) -> bool:
        return self.kind == "audio"


MODES: dict[str, ModeSpec] = {
    "auto": ModeSpec("auto", "auto", "guess audio/video per URL"),
    "video-best": ModeSpec(
        "video", "video best", "best video + best audio", "bv*+ba/b"
    ),
    "video-1080": ModeSpec(
        "video",
        "video 1080p",
        "up to 1080p",
        "bv*[height<=1080]+ba/b[height<=1080]",
    ),
    "video-720": ModeSpec(
        "video", "video 720p", "up to 720p", "bv*[height<=720]+ba/b[height<=720]"
    ),
    "audio-best": ModeSpec(
        "audio", "audio best", "MP3 quality 0", audio_quality="0"
    ),
    "audio-high": ModeSpec(
        "audio", "audio high", "MP3 quality 2", audio_quality="2"
    ),
}
DEFAULT_MODE = "video-best"


def resolve_mode(mode: str, url: str) -> ModeSpec:
    key = mode.strip().lower() or "auto"
    if key not in MODES:
        raise DlerError(
            "Unknown mode: "
            + ", ".join(MODES),
            "invalid_mode",
        )
    spec = MODES[key]
    if spec.kind == "auto":
        spec = MODES["audio-best" if guess_download_kind(url) == "audio" else "video-best"]
    return spec


def read_url_file(path: str | Path) -> list[str]:
    source = Path(path).expanduser()
    if source.is_dir():
        raise DlerError(
            f"/import expects a URL list file, not a directory: {source}",
            "url_file_is_directory",
        )
    if not source.is_file():
        raise DlerError(f"URL list not found: {source}", "url_file_not_found")
    try:
        if source.stat().st_size > 2 * 1024 * 1024:
            raise DlerError("URL list is larger than 2 MiB", "url_file_too_large")
        content = source.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        raise DlerError("URL list must be UTF-8 text", "invalid_url_file") from error
    except OSError as error:
        raise DlerError(f"Could not read URL list: {error}", "url_file_error") from error

    urls: list[str] = []
    seen: set[str] = set()
    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        value = raw_line.strip()
        if not value or value.startswith("#"):
            continue
        parsed = urlparse(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise DlerError(
                f"Invalid URL on line {line_number}: {value}",
                "invalid_url",
            )
        if value not in seen:
            seen.add(value)
            urls.append(value)

    if not urls:
        raise DlerError("URL list is empty", "empty_url_file")
    return urls


def complete_path(value: str, *, directories_only: bool = False) -> str:
    expanded = os.path.expanduser(value)
    if not expanded:
        return ""

    candidate = Path(expanded)
    if expanded.endswith(os.sep) or candidate.is_dir():
        directory = candidate
        prefix = ""
    else:
        directory = candidate.parent
        prefix = candidate.name

    try:
        matches = sorted(
            child
            for child in directory.iterdir()
            if child.name.startswith(prefix)
            and (not directories_only or child.is_dir())
        )
    except OSError:
        return value
    if not matches:
        return value
    if len(matches) == 1:
        match = matches[0]
        result = str(match)
        if match.is_dir() and not result.endswith(os.sep):
            result += os.sep
        return result

    common = os.path.commonprefix([str(match) for match in matches])
    return common or value


def path_suggestions(
    value: str,
    *,
    directories_only: bool = False,
    limit: int = 10,
) -> list[Path]:
    expanded = os.path.expanduser(value)
    if not expanded:
        expanded = str(Path.cwd()) + os.sep
    candidate = Path(expanded)
    if expanded.endswith(os.sep) or candidate.is_dir():
        directory = candidate
        prefix = ""
    else:
        directory = candidate.parent
        prefix = candidate.name
    try:
        children = [
            child
            for child in directory.iterdir()
            if (not child.name.startswith(".") or prefix.startswith("."))
            and (not directories_only or child.is_dir())
        ]
    except OSError:
        return []

    matches = [child for child in children if child.name.startswith(prefix)]
    if not matches and prefix:
        names = [child.name for child in children]
        close_names = get_close_matches(prefix, names, n=limit, cutoff=0.45)
        by_name = {child.name: child for child in children}
        matches = [by_name[name] for name in close_names if name in by_name]

    matches.sort(key=lambda child: (not child.is_dir(), child.name.lower()))
    return matches[:limit]


def find_binary(name: str) -> str | None:
    return shutil.which(name)


def require_binary(name: str) -> str:
    path = find_binary(name)
    if not path:
        raise DlerError(f"{name} is not installed", "missing_dependency")
    return path


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "dler" / "config.json"


def load_config() -> dict[str, Any]:
    path = config_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_config(values: dict[str, Any]) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    current = load_config()
    current.update(values)
    atomic_write_text(
        path,
        json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        private=True,
    )


def atomic_write_text(path: Path, content: str, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        temporary_path.chmod(0o600 if private else 0o644)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _looks_like_json_cookie(content: str) -> bool:
    return content.lstrip().startswith(("{", "["))


SESSION_SCHEMA_VERSION = 1
SESSION_KEEP = 20
SESSION_FINISHED_STATUSES = {"completed", "cancelled"}


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "dler"


def sessions_dir() -> Path:
    return state_dir() / "sessions"


def _new_session_id() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"


def _read_session_file(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        return None
    return payload


def list_sessions(
    directory: Path | None = None,
    *,
    exclude_id: str | None = None,
) -> list[dict[str, Any]]:
    folder = Path(directory).expanduser() if directory is not None else sessions_dir()
    try:
        paths = list(folder.glob("*.json"))
    except OSError:
        return []
    sessions: list[dict[str, Any]] = []
    for path in paths:
        payload = _read_session_file(path)
        if payload is None:
            continue
        if exclude_id is not None and str(payload.get("id") or "") == exclude_id:
            continue
        payload["path"] = str(path)
        sessions.append(payload)
    sessions.sort(
        key=lambda item: float(
            item.get("updated_at") or item.get("created_at") or 0
        ),
        reverse=True,
    )
    return sessions


def prune_sessions(directory: Path, keep: int = SESSION_KEEP) -> None:
    try:
        paths = sorted(
            directory.glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for path in paths[keep:]:
        try:
            path.unlink()
        except OSError:
            pass


def session_task_counts(payload: dict[str, Any]) -> tuple[int, int]:
    tasks = payload.get("tasks")
    values = tasks if isinstance(tasks, list) else []
    finished = sum(
        1
        for task in values
        if isinstance(task, dict)
        and task.get("status") in SESSION_FINISHED_STATUSES
    )
    return len(values), finished


def _json_cookie_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        candidates = payload.get("cookies")
        if isinstance(candidates, list):
            payload = candidates
    if not isinstance(payload, list):
        raise DlerError(
            "Cookie JSON must be an array or contain a cookies array",
            "invalid_cookie_json",
        )
    items = [item for item in payload if isinstance(item, dict)]
    if not items:
        raise DlerError("Cookie JSON contains no cookies", "invalid_cookie_json")
    return items


def _netscape_lines_from_json(payload: Any) -> list[str]:
    items = _json_cookie_items(payload)
    lines = [
        "# Netscape HTTP Cookie File",
        "# Converted from JSON by dler",
    ]
    for item in items:
        domain = str(item.get("domain") or "").strip()
        name = str(item.get("name") or "").strip()
        if not domain or not name:
            continue
        domain_field = f"#HttpOnly_{domain}" if item.get("httpOnly") else domain
        cookie_path = str(item.get("path") or "/").strip() or "/"
        secure = "TRUE" if bool(item.get("secure")) else "FALSE"
        host_only = bool(item.get("hostOnly", False))
        include_subdomains = domain.startswith(".") or not host_only
        expiration = item.get("expirationDate")
        if item.get("session") or not isinstance(expiration, (int, float)):
            expiry = 0
        else:
            expiry = max(0, int(expiration))
        value = str(item.get("value") or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")
        lines.append(
            "\t".join(
                [
                    domain_field,
                    "TRUE" if include_subdomains else "FALSE",
                    cookie_path,
                    secure,
                    str(expiry),
                    name,
                    value,
                ]
            )
        )
    if len(lines) <= 2:
        raise DlerError("Cookie JSON contains no usable cookies", "invalid_cookie_json")
    return lines


def _netscape_cookie_count(content: str) -> int:
    count = 0
    for line in content.splitlines():
        stripped = line.lstrip()
        if not stripped or (
            stripped.startswith("#") and not stripped.startswith("#HttpOnly_")
        ):
            continue
        fields = stripped.split("\t")
        if len(fields) >= 7:
            count += 1
    return count


def inspect_cookie_text(content: str, *, expect_json: bool = False) -> tuple[str, int]:
    if expect_json or _looks_like_json_cookie(content):
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as error:
            raise DlerError(f"Invalid cookie JSON: {error.msg}", "invalid_cookie_json") from error
        count = len(_json_cookie_items(payload))
        return "JSON", count

    count = _netscape_cookie_count(content)
    if count == 0:
        raise DlerError(
            "Cookie file is neither JSON nor a Netscape cookie file",
            "invalid_cookie_file",
        )
    return "Netscape", count


def prepare_cookie_file(path: str | Path) -> Path:
    source = Path(path).expanduser().resolve()
    try:
        stat = source.stat()
        content = source.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise DlerError(f"Could not read cookie file: {error}", "cookie_not_found") from error

    expect_json = source.suffix.lower() == ".json" or _looks_like_json_cookie(content)
    if not expect_json:
        inspect_cookie_text(content)
        return source

    try:
        payload = json.loads(content)
    except json.JSONDecodeError as error:
        raise DlerError(f"Invalid cookie JSON: {error.msg}", "invalid_cookie_json") from error
    lines = _netscape_lines_from_json(payload)
    digest = hashlib.sha256(
        f"{source}\0{stat.st_mtime_ns}\0{stat.st_size}".encode()
    ).hexdigest()[:20]
    cache_root = Path(
        os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")
    ).expanduser() / "dler" / "cookies"
    converted = cache_root / f"{digest}.txt"
    if not converted.exists():
        atomic_write_text(converted, "\n".join(lines) + "\n", private=True)
    return converted


def cookie_summary(path: str | Path) -> str:
    source = Path(path).expanduser()
    try:
        content = source.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise DlerError(f"Could not read cookie file: {error}", "cookie_not_found") from error
    kind, count = inspect_cookie_text(
        content,
        expect_json=source.suffix.lower() == ".json",
    )
    prepare_cookie_file(source)
    return f"{kind} · {count} cookies"


def default_cookie_path() -> Path:
    return config_path().parent / "cookies.txt"


def resolve_cookie(
    explicit: str | None = None, config: dict[str, Any] | None = None
) -> str | None:
    values = config if config is not None else load_config()
    value = explicit if explicit is not None else os.environ.get("DLER_COOKIE")
    if value is None:
        value = values.get("cookie")
    if not value:
        return None

    path = Path(str(value)).expanduser()
    if not path.is_file():
        raise DlerError(f"Cookie file not found: {path}", "cookie_not_found")
    prepare_cookie_file(path)
    return str(path.resolve())


def default_download_dir() -> Path:
    value = os.environ.get("DLER_DOWNLOAD_DIR")
    return Path(value).expanduser() if value else Path.home() / "Downloads"


def resolve_output_dir(
    explicit: str | None = None, config: dict[str, Any] | None = None
) -> Path:
    values = config if config is not None else load_config()
    value = explicit if explicit is not None else os.environ.get("DLER_DOWNLOAD_DIR")
    if value is None:
        value = values.get("download_dir")
    path = Path(value).expanduser() if value else default_download_dir()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise DlerError(
            f"Could not create download directory: {path}: {error}",
            "output_not_writable",
        ) from error
    if not os.access(path, os.W_OK):
        raise DlerError(
            f"Download directory is not writable: {path}",
            "output_not_writable",
        )
    return path.resolve()


def cookie_args(cookie_path: str | None) -> list[str]:
    if not cookie_path:
        return []
    return ["--cookies", str(prepare_cookie_file(cookie_path))]


_YT_DLP_BROWSERS = {
    "firefox": "firefox",
    "chrome": "chrome",
    "google-chrome": "chrome",
    "chromium": "chromium",
    "brave": "brave",
    "edge": "edge",
    "microsoft-edge": "edge",
    "opera": "opera",
    "vivaldi": "vivaldi",
    "whale": "whale",
}


def _normalize_browser_name(value: str) -> str | None:
    raw = value.strip().lower()
    name, separator, profile = raw.partition(":")
    for fragment, browser in _YT_DLP_BROWSERS.items():
        if fragment in name:
            return browser + (separator + profile if separator else "")
    return None


def detect_default_browser(config: dict[str, Any] | None = None) -> str | None:
    values = config if config is not None else load_config()
    override = os.environ.get("DLER_BROWSER_COOKIE")
    if override is None:
        override = values.get("browser")
    if override is not None:
        value = str(override).strip()
        return _normalize_browser_name(value) or value or None
    commands = (
        ["xdg-settings", "get", "default-web-browser"],
    )
    for command in commands:
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if completed.returncode != 0:
            continue
        desktop = completed.stdout.strip().lower()
        stem = desktop.removesuffix(".desktop")
        browser = _normalize_browser_name(stem)
        if browser:
            return browser
        if stem == "omarchy-browser":
            for resolver in (
                ["omarchy-cmd-default-browser"],
                ["omarchy-default-browser"],
            ):
                try:
                    resolved = subprocess.run(
                        resolver,
                        capture_output=True,
                        text=True,
                        timeout=2,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if resolved.returncode != 0:
                    continue
                browser = _normalize_browser_name(
                    resolved.stdout.strip().removesuffix(".desktop")
                )
                if browser:
                    return browser
    return None


def browser_cookie_args(browser: str | None) -> list[str]:
    if not browser:
        return []
    specification = browser
    browser_name = browser.split(":", 1)[0].split("+", 1)[0]
    if (
        "+" not in browser
        and browser_name in {"chrome", "chromium", "brave", "edge", "vivaldi"}
        and os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        and shutil.which("gnome-keyring-daemon")
        and shutil.which("secret-tool")
    ):
        try:
            subprocess.run(
                [
                    "gnome-keyring-daemon",
                    "--start",
                    "--components=secrets",
                ],
                capture_output=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        else:
            specification = f"{browser}+gnomekeyring"
    return ["--cookies-from-browser", specification]


def ytdlp_config_path() -> Path:
    """Return the dler-managed file containing raw yt-dlp arguments."""
    return config_path().parent / "yt-dlp.args"


def ensure_ytdlp_config() -> Path:
    path = ytdlp_config_path()
    if not path.exists():
        atomic_write_text(path, "", private=True)
    return path


def parse_ytdlp_args_text(content: str) -> list[str]:
    args: list[str] = []
    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            parts = shlex.split(line)
        except ValueError as error:
            raise DlerError(
                f"Invalid yt-dlp setup on line {line_number}: {error}",
                "invalid_ytdlp_setup",
            ) from error
        if not parts or not parts[0].startswith("-"):
            raise DlerError(
                f"yt-dlp setup line {line_number} must begin with an option",
                "invalid_ytdlp_setup",
            )
        args.extend(parts)
    return args


def format_ytdlp_args(args: Sequence[str]) -> str:
    """Render one yt-dlp option group per line."""
    def render(value: str) -> str:
        if value and not any(
            character.isspace() or character in {"'", '"', "\\", "#"}
            for character in value
        ):
            return value
        return shlex.quote(value)

    lines: list[list[str]] = []
    for value in args:
        if value.startswith("-") or not lines:
            lines.append([value])
        else:
            lines[-1].append(value)
    return "\n".join(" ".join(render(value) for value in line) for line in lines) + (
        "\n" if lines else ""
    )


def _clean_ytdlp_args_text(content: str) -> str:
    """Keep only active option lines; template comments are not configuration."""
    return "\n".join(
        line.strip()
        for line in content.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ).strip()


def read_ytdlp_args(path: str | Path | None = None) -> list[str]:
    if path is not None:
        source = Path(path).expanduser()
        try:
            return parse_ytdlp_args_text(source.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except OSError as error:
            raise DlerError(
                f"Could not read yt-dlp setup: {error}",
                "ytdlp_setup_error",
            ) from error

    source = ytdlp_config_path()
    try:
        args_text = source.read_text(encoding="utf-8")
    except FileNotFoundError:
        config = load_config()
        configured_list = config.get("ytdlp_args")
        if isinstance(configured_list, list) and all(
            isinstance(value, str) for value in configured_list
        ):
            args = list(configured_list)
            if args:
                atomic_write_text(source, format_ytdlp_args(args), private=True)
            return args
        configured_text = config.get("ytdlp_args_text")
        if isinstance(configured_text, str):
            cleaned = _clean_ytdlp_args_text(configured_text)
            if cleaned:
                atomic_write_text(source, cleaned + "\n", private=True)
            return parse_ytdlp_args_text(cleaned)
        return []
    except OSError as error:
        raise DlerError(f"Could not read yt-dlp setup: {error}", "ytdlp_setup_error") from error
    return parse_ytdlp_args_text(args_text)


def fetch_info(
    url: str,
    *,
    cookie_path: str | None = None,
    extra_ytdlp_args: Sequence[str] | None = None,
    timeout: float = 120,
    ytdlp: str | None = None,
    browser: str | None = None,
    on_start: Callable[[subprocess.Popen[str]], None] | None = None,
) -> MediaInfo:
    normalized_url = normalize_url(url)
    executable = ytdlp or require_binary("yt-dlp")
    command = [
        executable,
        "--dump-single-json",
        "--no-playlist",
        *cookie_args(cookie_path),
        *(browser_cookie_args(browser) if not cookie_path else []),
        *(extra_ytdlp_args or []),
        "--",
        normalized_url,
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as error:
        raise DlerError(f"Could not start yt-dlp: {error}", "process_error") from error

    if on_start is not None:
        on_start(process)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        process.kill()
        process.communicate()
        raise DlerError(
            "Timed out while reading video information", "timeout"
        ) from error

    if process.returncode != 0:
        detail = (stderr or "").strip() or "Could not read video information"
        raise DlerError(detail[-4000:], "ytdlp_error")

    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise DlerError("yt-dlp returned invalid JSON", "invalid_response") from error
    if not isinstance(payload, dict):
        raise DlerError("yt-dlp returned an invalid media object", "invalid_response")
    return MediaInfo.from_ytdlp(payload)


def build_download_command(
    url: str,
    *,
    audio: bool = False,
    output_dir: Path,
    format_selector: str = "",
    audio_quality: str = "0",
    cookie_path: str | None = None,
    extra_ytdlp_args: Sequence[str] | None = None,
    ytdlp: str | None = None,
    browser: str | None = None,
) -> list[str]:
    executable = ytdlp or require_binary("yt-dlp")
    command = [
        executable,
        "--newline",
        "--no-playlist",
        *cookie_args(cookie_path),
        *(browser_cookie_args(browser) if not cookie_path else []),
    ]
    if audio:
        command.extend(
            [
                "--format",
                "ba/b",
                "--extract-audio",
                "--audio-format",
                "mp3",
                "--audio-quality",
                audio_quality,
            ]
        )
    else:
        command.extend(["--format", format_selector.strip() or "bv*+ba/b"])
    command.extend(
        [
            "--output",
            str(output_dir / "%(title)s.%(ext)s"),
            *(extra_ytdlp_args or []),
            "--",
            url,
        ]
    )
    return command


class DownloadManager:
    """Runs a small yt-dlp queue and exposes snapshots safe for terminal UI use."""

    def __init__(
        self,
        *,
        output_dir: Path,
        cookie_path: str | None = None,
        browser_cookie: str | None = None,
        max_concurrent: int = 3,
        on_change: Callable[[], None] | None = None,
        extra_ytdlp_args: Sequence[str] | None = None,
        ytdlp: str | None = None,
        session_dir: Path | None = None,
        resolve_titles: bool = False,
    ) -> None:
        self.output_dir = output_dir
        self.cookie_path = cookie_path
        self.browser_cookie = browser_cookie
        self.max_concurrent = max(1, max_concurrent)
        self.on_change = on_change
        self.extra_ytdlp_args = list(extra_ytdlp_args or [])
        self.ytdlp = ytdlp
        self._tasks: list[DownloadTask] = []
        self._lock = threading.RLock()
        self._active = 0
        self._closed = False
        self._title_queue: queue.Queue[str | None] | None = None
        self._title_seen: set[str] = set()
        self._title_stop = threading.Event()
        self._meta_processes: set[subprocess.Popen[str]] = set()
        if resolve_titles:
            self._title_queue = queue.Queue()
            for _ in range(2):
                threading.Thread(
                    target=self._title_worker, daemon=True
                ).start()
        self.session_id = _new_session_id()
        self.session_started_at = time.time()
        self.session_dir = (
            Path(session_dir).expanduser() if session_dir is not None else None
        )
        self.session_path = (
            self.session_dir / f"{self.session_id}.json"
            if self.session_dir is not None
            else None
        )

    def bind_output(self, output_dir: Path) -> None:
        with self._lock:
            self.output_dir = output_dir

    def set_cookie(self, cookie_path: str | None) -> None:
        with self._lock:
            self.cookie_path = cookie_path

    def set_browser_cookie(self, browser: str | None) -> None:
        with self._lock:
            self.browser_cookie = browser

    def set_extra_ytdlp_args(self, args: Sequence[str]) -> None:
        with self._lock:
            self.extra_ytdlp_args = list(args)

    def add(
        self,
        url: str,
        title: str,
        kind: str = "video",
        format_selector: str = "",
        audio_quality: str = "0",
    ) -> str:
        normalized_url = normalize_url(url)
        task_id = uuid.uuid4().hex[:8]
        with self._lock:
            task = DownloadTask(
                id=task_id,
                url=normalized_url,
                title=title.strip() or normalized_url,
                kind=kind,
                format_selector=format_selector,
                audio_quality=audio_quality,
            )
            self._tasks.append(task)
            self._enqueue_metadata_locked(task)
            self._persist_locked()
        self._notify()
        return task_id

    def download(
        self,
        url: str,
        title: str,
        kind: str = "video",
        format_selector: str = "",
        audio_quality: str = "0",
    ) -> str:
        task_id = self.add(url, title, kind, format_selector, audio_quality)
        self.start(task_id)
        return task_id

    def update_title(self, url: str, title: str, size: str = "") -> None:
        with self._lock:
            changed = False
            estimate = f"~{size}" if size else ""
            for task in self._tasks:
                if task.url != url:
                    continue
                if title and task.title != title:
                    task.title = title
                    changed = True
                if estimate and (not task.size or task.size.startswith("~")):
                    if task.size != estimate:
                        task.size = estimate
                        changed = True
            if changed:
                self._persist_locked()
        if changed:
            self._notify()

    @staticmethod
    def _title_is_url(title: str) -> bool:
        return title.startswith(("http://", "https://"))

    def _metadata_needed(self, task: DownloadTask) -> bool:
        return self._title_is_url(task.title) or not task.size

    def _enqueue_metadata_locked(self, task: DownloadTask) -> None:
        if self._title_queue is None or self._title_stop.is_set():
            return
        if not self._metadata_needed(task) or task.url in self._title_seen:
            return
        self._title_seen.add(task.url)
        self._title_queue.put(task.id)

    def _title_worker(self) -> None:
        pending = self._title_queue
        if pending is None:
            return
        while not self._title_stop.is_set():
            try:
                task_id = pending.get(timeout=0.5)
            except queue.Empty:
                continue
            if task_id is None:
                return
            if self._title_stop.is_set():
                return
            with self._lock:
                task = self._find_locked(task_id)
                if task is None or not self._metadata_needed(task):
                    continue
                url = task.url
                cookie_path = self.cookie_path
                browser = self.browser_cookie
                extra_args = tuple(self.extra_ytdlp_args)
                executable = self.ytdlp
            started: list[subprocess.Popen[str]] = []

            def track(process: subprocess.Popen[str]) -> None:
                with self._lock:
                    if self._closed:
                        self._signal_process(process, signal.SIGTERM)
                    else:
                        self._meta_processes.add(process)
                        started.append(process)

            try:
                info = fetch_info(
                    url,
                    cookie_path=cookie_path,
                    extra_ytdlp_args=extra_args,
                    timeout=45,
                    ytdlp=executable,
                    browser=browser,
                    on_start=track,
                )
            except (DlerError, OSError):
                continue
            finally:
                with self._lock:
                    for process in started:
                        self._meta_processes.discard(process)
            title = info.title.strip()
            if title and not self._title_is_url(title):
                self.update_title(url, title, info.size)

    def start(self, task_id: str) -> bool:
        with self._lock:
            task = self._find_locked(task_id)
            if not task or task.status not in {"pending", "queued"}:
                return False
            task.status = "queued"
            self._fill_slots_locked()
            self._persist_locked()
        self._notify()
        return True

    def start_all(self, kind: str | None = None) -> int:
        count = 0
        with self._lock:
            for task in self._tasks:
                if task.status != "pending":
                    continue
                if kind and task.kind != kind:
                    continue
                task.status = "queued"
                count += 1
            self._fill_slots_locked()
            if count:
                self._persist_locked()
        if count:
            self._notify()
        return count

    def cancel(self, task_id: str) -> bool:
        process: subprocess.Popen[str] | None = None
        was_paused = False
        with self._lock:
            task = self._find_locked(task_id)
            if not task or task.status in {"completed", "error", "cancelled"}:
                return False
            task.cancel_requested = True
            if task.process is None:
                if task.status == "starting":
                    task.status = "cancelling"
                else:
                    task.status = "cancelled"
                    task.finished_at = now()
            else:
                process = task.process
                task.status = "cancelling"
                was_paused = task.pause_requested
            self._persist_locked()
        if process is not None and process.poll() is None:
            if was_paused:
                self._signal_process(process, signal.SIGCONT)
            self._signal_process(process, signal.SIGTERM)
            threading.Thread(
                target=self._force_kill_after, args=(process,), daemon=True
            ).start()
        self._notify()
        return True

    def pause(self, task_id: str) -> bool:
        process: subprocess.Popen[str] | None = None
        with self._lock:
            task = self._find_locked(task_id)
            if not task or task.status not in {
                "pending",
                "queued",
                "starting",
                "downloading",
            }:
                return False
            task.resume_status = task.status
            task.pause_requested = True
            task.status = "paused"
            process = task.process
            self._persist_locked()
        if process is not None and process.poll() is None:
            self._signal_process(process, signal.SIGSTOP)
        self._notify()
        return True

    def resume(self, task_id: str) -> bool:
        process: subprocess.Popen[str] | None = None
        with self._lock:
            task = self._find_locked(task_id)
            if not task or task.status != "paused":
                return False
            target = task.resume_status if task.resume_status in {
                "pending",
                "queued",
                "starting",
                "downloading",
            } else "queued"
            task.pause_requested = False
            task.status = target
            task.resume_status = ""
            process = task.process
            if target == "queued":
                self._fill_slots_locked()
            self._persist_locked()
        if process is not None and process.poll() is None:
            self._signal_process(process, signal.SIGCONT)
        self._notify()
        return True

    def pause_all(self) -> int:
        processes: list[subprocess.Popen[str]] = []
        count = 0
        with self._lock:
            for task in self._tasks:
                if task.status not in {
                    "pending",
                    "queued",
                    "starting",
                    "downloading",
                }:
                    continue
                task.resume_status = task.status
                task.pause_requested = True
                task.status = "paused"
                count += 1
                if task.process is not None:
                    processes.append(task.process)
            if count:
                self._persist_locked()
        for process in processes:
            if process.poll() is None:
                self._signal_process(process, signal.SIGSTOP)
        if count:
            self._notify()
        return count

    def resume_all(self) -> int:
        processes: list[subprocess.Popen[str]] = []
        count = 0
        with self._lock:
            for task in self._tasks:
                if task.status != "paused":
                    continue
                target = task.resume_status if task.resume_status in {
                    "pending",
                    "queued",
                    "starting",
                    "downloading",
                } else "queued"
                task.pause_requested = False
                task.status = target
                task.resume_status = ""
                count += 1
                if task.process is not None:
                    processes.append(task.process)
            if count:
                self._fill_slots_locked()
                self._persist_locked()
        for process in processes:
            if process.poll() is None:
                self._signal_process(process, signal.SIGCONT)
        if count:
            self._notify()
        return count

    def paused_count(self) -> int:
        with self._lock:
            return sum(1 for task in self._tasks if task.status == "paused")

    def retry(self, task_id: str) -> bool:
        with self._lock:
            task = self._find_locked(task_id)
            if not task or task.status not in {"error", "cancelled"}:
                return False
            task.status = "queued"
            task.progress = 0
            task.speed = ""
            task.eta = ""
            task.size = ""
            task.error = ""
            task.output_tail.clear()
            task.cancel_requested = False
            task.pause_requested = False
            task.resume_status = ""
            task.remove_requested = False
            task.started_at = None
            task.finished_at = None
            self._enqueue_metadata_locked(task)
            self._fill_slots_locked()
            self._persist_locked()
        self._notify()
        return True

    def clear_finished(self) -> int:
        with self._lock:
            previous = len(self._tasks)
            self._tasks = [
                task
                for task in self._tasks
                if task.status not in {"completed", "error", "cancelled"}
            ]
            removed = previous - len(self._tasks)
            if removed:
                self._persist_locked()
        if removed:
            self._notify()
        return removed

    def remove(self, task_id: str) -> bool:
        with self._lock:
            task = self._find_locked(task_id)
            if not task:
                return False
            if task.process is not None or task.status in {
                "starting",
                "downloading",
                "cancelling",
            }:
                task.cancel_requested = True
                task.remove_requested = True
                process = task.process
                was_paused = task.pause_requested
            else:
                process = None
                was_paused = False
                self._tasks.remove(task)
            self._persist_locked()
        if process is not None and process.poll() is None:
            if was_paused:
                self._signal_process(process, signal.SIGCONT)
            self._signal_process(process, signal.SIGTERM)
            threading.Thread(
                target=self._force_kill_after, args=(process,), daemon=True
            ).start()
        if process is None:
            self._notify()
        return True

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [task.snapshot() for task in self._tasks]

    def restore_session(
        self,
        records: Sequence[Any],
        *,
        auto_start: bool = True,
    ) -> tuple[int, int, int]:
        """Restore a saved session into the queue.

        Finished entries are restored as completed/cancelled rows so the
        session is visible; only unfinished entries are started. Returns
        ``(restored, restored_finished, duplicates)``.
        """
        restored = finished = duplicates = 0
        restored_tasks: list[DownloadTask] = []
        with self._lock:
            known = {task.url for task in self._tasks}
            for record in records:
                if not isinstance(record, dict):
                    continue
                url = str(record.get("url") or "").strip()
                if not url:
                    continue
                status = str(record.get("status") or "pending")
                if url in known:
                    duplicates += 1
                    continue
                if status in SESSION_FINISHED_STATUSES:
                    restored_status = status
                    progress = 100.0 if status == "completed" else 0.0
                    finished += 1
                elif status == "error":
                    restored_status = "error"
                    progress = 0.0
                else:
                    restored_status = "pending"
                    progress = 0.0
                task = DownloadTask(
                    id=uuid.uuid4().hex[:8],
                    url=url,
                    title=str(record.get("title") or url),
                    kind=str(record.get("kind") or "video"),
                    status=restored_status,
                    progress=progress,
                    size=str(record.get("size") or ""),
                    error=str(record.get("error") or "")
                    if status == "error"
                    else "",
                    format_selector=str(record.get("format_selector") or ""),
                    audio_quality=str(record.get("audio_quality") or "0"),
                )
                known.add(url)
                self._tasks.append(task)
                restored_tasks.append(task)
                restored += 1
            if auto_start:
                for task in restored_tasks:
                    if task.status == "pending":
                        task.status = "queued"
                if restored_tasks:
                    self._fill_slots_locked()
            for task in restored_tasks:
                self._enqueue_metadata_locked(task)
            self._persist_locked()
        if restored:
            self._notify()
        return restored, finished, duplicates

    def active_count(self) -> int:
        with self._lock:
            return self._active

    def wait_for_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._active == 0 and not any(
                    task.status in {"pending", "queued"}
                    for task in self._tasks
                ):
                    return True
            time.sleep(0.02)
        return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._title_stop.set()
            if self._title_queue is not None:
                for _ in range(2):
                    self._title_queue.put(None)
            processes = [
                task.process
                for task in self._tasks
                if task.process is not None and task.process.poll() is None
            ]
            processes.extend(self._meta_processes)
            self._meta_processes.clear()
            for task in self._tasks:
                if task.status in {"starting", "downloading", "paused", "cancelling"}:
                    task.cancel_requested = True
                    task.interrupted = True
                    task.status = "paused"
                    task.finished_at = None
            self._persist_locked()
        for process in processes:
            self._signal_process(process, signal.SIGCONT)
            self._signal_process(process, signal.SIGTERM)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and any(
            process.poll() is None for process in processes
        ):
            time.sleep(0.02)
        for process in processes:
            if process.poll() is None:
                self._signal_process(process, signal.SIGKILL)

    def _fill_slots_locked(self) -> None:
        if self._closed:
            return
        while self._active < self.max_concurrent:
            task = next(
                (candidate for candidate in self._tasks if candidate.status == "queued"),
                None,
            )
            if task is None:
                return
            task.status = "starting"
            self._active += 1
            threading.Thread(
                target=self._run_task,
                args=(task.id,),
                daemon=True,
                name=f"dler-download-{task.id}",
            ).start()

    def _run_task(self, task_id: str) -> None:
        with self._lock:
            task = self._find_locked(task_id)
            if not task:
                self._active = max(0, self._active - 1)
                return
            url = task.url
            audio = task.kind == "audio"
            format_selector = task.format_selector
            audio_quality = task.audio_quality
            task.started_at = now()

        try:
            command = build_download_command(
                url,
                audio=audio,
                output_dir=self.output_dir,
                format_selector=format_selector,
                audio_quality=audio_quality,
                cookie_path=self.cookie_path,
                browser=self.browser_cookie,
                extra_ytdlp_args=self.extra_ytdlp_args,
                ytdlp=self.ytdlp,
            )
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
        except (DlerError, OSError) as error:
            self._finish_error(task_id, f"Could not start yt-dlp: {error}")
            return

        with self._lock:
            task.process = process
            cancel_now = task.cancel_requested
            pause_now = task.pause_requested
            if cancel_now:
                task.status = "cancelling"
            elif pause_now:
                task.status = "paused"
            else:
                task.status = "downloading"
            self._persist_locked()
        if cancel_now:
            self._signal_process(process, signal.SIGTERM)
        elif pause_now:
            self._signal_process(process, signal.SIGSTOP)
        self._notify()

        assert process.stdout is not None
        output_path = ""
        try:
            for raw_line in process.stdout:
                line = _ANSI_RE.sub("", raw_line).strip()
                if not line:
                    continue
                destination = parse_destination_line(line)
                if destination:
                    output_path = destination
                with self._lock:
                    task.output_tail.append(line)
                    parsed = parse_progress_details(line)
                    if parsed:
                        progress, speed, eta, size = parsed
                        task.progress = progress
                        task.speed = speed
                        task.eta = eta
                        if size:
                            task.size = size
                self._notify()
        finally:
            process.stdout.close()

        return_code = process.wait()
        with self._lock:
            task.process = None
            task.finished_at = now()
            if task.cancel_requested and task.interrupted:
                task.status = "paused"
                task.finished_at = None
            elif task.cancel_requested:
                task.status = "cancelled"
            elif return_code == 0:
                task.status = "completed"
                task.progress = 100.0
                task.speed = ""
                task.eta = ""
                final_size = _path_size(output_path)
                if final_size:
                    task.size = final_size
            else:
                task.status = "error"
                detail = "\n".join(task.output_tail).strip()
                task.error = detail[-2000:] or f"yt-dlp exited with status {return_code}"
            if task.remove_requested and task in self._tasks:
                self._tasks.remove(task)
            self._active = max(0, self._active - 1)
            self._fill_slots_locked()
            self._persist_locked()
        self._notify()

    def _finish_error(self, task_id: str, message: str) -> None:
        with self._lock:
            task = self._find_locked(task_id)
            if task:
                task.status = "cancelled" if task.cancel_requested else "error"
                task.error = "" if task.cancel_requested else message
                task.process = None
                task.finished_at = now()
                if task.remove_requested:
                    self._tasks.remove(task)
            self._active = max(0, self._active - 1)
            self._fill_slots_locked()
            self._persist_locked()
        self._notify()

    def _signal_process(self, process: subprocess.Popen[str], sig: int) -> None:
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                process.send_signal(sig)
            except ProcessLookupError:
                pass

    def _force_kill_after(self, process: subprocess.Popen[str]) -> None:
        time.sleep(1.0)
        if process.poll() is None:
            self._signal_process(process, signal.SIGKILL)

    def _find_locked(self, task_id: str) -> DownloadTask | None:
        return next((task for task in self._tasks if task.id == task_id), None)

    def _persist_locked(self) -> None:
        if self.session_path is None or self.session_dir is None:
            return
        if not self._tasks:
            try:
                self.session_path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        payload = {
            "schema": SESSION_SCHEMA_VERSION,
            "id": self.session_id,
            "created_at": self.session_started_at,
            "updated_at": time.time(),
            "tasks": [
                {
                    "url": task.url,
                    "title": task.title,
                    "kind": task.kind,
                    "status": task.status,
                    "progress": task.progress,
                    "size": task.size,
                    "error": task.error,
                    "format_selector": task.format_selector,
                    "audio_quality": task.audio_quality,
                }
                for task in self._tasks
            ],
        }
        try:
            atomic_write_text(
                self.session_path,
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                private=True,
            )
            prune_sessions(self.session_dir)
        except OSError:
            pass

    def _notify(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:
            pass


def doctor_checks(
    *,
    output_dir: Path | None = None,
    cookie_path: str | None = None,
    browser_cookie: str | None = None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for name in ("yt-dlp", "mpv", "ffmpeg"):
        path = find_binary(name)
        checks.append(
            {
                "name": name,
                "ok": bool(path),
                "value": path or "missing",
                "hint": "" if path else f"Install {name}",
            }
        )

    if output_dir is None:
        try:
            output_dir = default_download_dir()
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            checks.append(
                {
                    "name": "download_directory",
                    "ok": False,
                    "value": str(default_download_dir()),
                    "hint": str(error),
                }
            )
        else:
            checks.append(
                {
                    "name": "download_directory",
                    "ok": os.access(output_dir, os.W_OK),
                    "value": str(output_dir),
                    "hint": "",
                }
            )
    else:
        checks.append(
            {
                "name": "download_directory",
                "ok": output_dir.is_dir() and os.access(output_dir, os.W_OK),
                "value": str(output_dir),
                "hint": "",
            }
        )

    checks.append(
        {
            "name": "cookie_auth",
            "ok": True,
            "value": cookie_path or "not configured (optional)",
            "hint": "",
        }
    )
    checks.append(
        {
            "name": "browser_cookie",
            "ok": True,
            "value": browser_cookie
            or "no supported default browser detected",
            "hint": "",
        }
    )
    return checks


def run_streaming(
    command: Sequence[str],
    *,
    on_line: Callable[[str], None] | None = None,
) -> int:
    try:
        process = subprocess.Popen(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
    except OSError as error:
        raise DlerError(f"Could not start process: {error}", "process_error") from error

    assert process.stdout is not None
    for line in process.stdout:
        if on_line:
            on_line(line.rstrip("\n"))
    return process.wait()
