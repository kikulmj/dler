from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .core import (
    DEFAULT_MODE,
    DlerError,
    build_download_command,
    detect_default_browser,
    doctor_checks,
    fetch_info,
    load_config,
    parse_destination_line,
    prepare_cookie_file,
    read_url_file,
    read_ytdlp_args,
    require_binary,
    resolve_cookie,
    resolve_mode,
    resolve_output_dir,
    run_streaming,
    save_config,
)
from .tui import run_tui


COMMANDS = {"tui", "info", "download", "play", "doctor", "ytdlp"}
JSON_SCHEMA_VERSION = 1


class DlerArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, json_mode: bool = False, **kwargs: Any) -> None:
        self.json_mode = json_mode
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> None:
        if self.json_mode:
            emit_json(
                False,
                error={"code": "invalid_arguments", "message": message},
            )
            raise SystemExit(2)
        super().error(message)


def emit_json(
    ok: bool,
    *,
    data: Any = None,
    error: dict[str, str] | None = None,
) -> None:
    payload = {
        "schema_version": JSON_SCHEMA_VERSION,
        "ok": ok,
        "data": data,
        "error": error,
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()


def build_parser(argv: Sequence[str]) -> DlerArgumentParser:
    json_mode = "--json" in argv
    parser = DlerArgumentParser(
        prog="dler",
        json_mode=json_mode,
        description="yt-dlp TUI and composable command-line downloader.",
        epilog=(
            "Examples:\n"
            "  dler\n"
            "  dler 'https://www.youtube.com/watch?v=...'\n"
            "  dler info 'https://...' --json\n"
            "  dler download 'https://...' --audio --out ~/Music\n"
            "  dler play 'https://...'\n"
            "  dler ytdlp --version"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"dler {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    tui = subparsers.add_parser("tui", help="Open the interactive terminal interface.")
    tui.add_argument("url", nargs="?", default="", help="Video URL to load.")
    tui.add_argument("--cookie", help="Netscape cookie file.")
    tui.add_argument("--out", help="Download directory.")
    tui.set_defaults(handler=command_tui)

    info = subparsers.add_parser(
        "info", help="Read normalized metadata for one URL."
    )
    info.add_argument("url", help="Video URL.")
    info.add_argument("--cookie", help="Netscape cookie file.")
    info.add_argument("--json", action="store_true", help="Emit stable JSON.")
    info.set_defaults(handler=command_info)

    download = subparsers.add_parser(
        "download", help="Download one or more URLs with yt-dlp."
    )
    download.add_argument("url", nargs="*", help="One or more video URLs.")
    download.add_argument(
        "--url-file",
        help="UTF-8 text file with one URL per line.",
    )
    download.add_argument("--audio", action="store_true", help="Extract MP3 audio.")
    download.add_argument(
        "--mode",
        default="",
        help="Download mode: auto, video-best, video-1080, video-720, "
        "audio-best, audio-high.",
    )
    download.add_argument("--format", default="", help="yt-dlp format selector.")
    download.add_argument("--out", help="Download directory.")
    download.add_argument("--cookie", help="Netscape cookie file.")
    download.add_argument(
        "--dry-run",
        action="store_true",
        help="Read metadata without writing files.",
    )
    download.add_argument("--json", action="store_true", help="Emit stable JSON.")
    download.set_defaults(handler=command_download)

    play = subparsers.add_parser("play", help="Play a URL with mpv.")
    play.add_argument("url", help="Video URL.")
    play.add_argument("--cookie", help="Netscape cookie file.")
    play.add_argument(
        "--detach",
        action="store_true",
        help="Return immediately instead of waiting for mpv.",
    )
    play.add_argument("--json", action="store_true", help="Emit stable JSON.")
    play.set_defaults(handler=command_play)

    doctor = subparsers.add_parser(
        "doctor", help="Check dependencies, output directory, and optional auth."
    )
    doctor.add_argument("--cookie", help="Check a specific cookie file.")
    doctor.add_argument("--out", help="Check a specific output directory.")
    doctor.add_argument("--json", action="store_true", help="Emit stable JSON.")
    doctor.set_defaults(handler=command_doctor)

    raw = subparsers.add_parser(
        "ytdlp",
        help="Pass arguments directly to yt-dlp (raw escape hatch).",
        add_help=False,
    )
    raw.add_argument("args", nargs=argparse.REMAINDER)
    raw.set_defaults(handler=command_ytdlp)

    if json_mode:
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for child_parser in action.choices.values():
                    child_parser.json_mode = True

    return parser


def normalize_argv(argv: Sequence[str]) -> list[str]:
    values = list(argv)
    if not values:
        return ["tui"]
    if values[0] in COMMANDS or values[0] in {"-h", "--help", "--version"}:
        return values
    if not values[0].startswith("-"):
        return ["tui", *values]
    return values


def command_tui(args: argparse.Namespace) -> int:
    output_dir = resolve_output_dir(args.out) if args.out else None
    updates: dict[str, Any] = {}
    if args.out:
        updates["download_dir"] = str(output_dir)
    if args.cookie:
        updates["cookie"] = resolve_cookie(args.cookie) or ""
    if updates:
        save_config(updates)
    return run_tui(
        initial_url=args.url,
        cookie_path=args.cookie,
        output_dir=output_dir,
    )


def command_info(args: argparse.Namespace) -> int:
    config = load_config()
    cookie = resolve_cookie(args.cookie, config)
    if args.cookie:
        save_config({"cookie": cookie or ""})
    media = fetch_info(
        args.url,
        cookie_path=cookie,
        extra_ytdlp_args=read_ytdlp_args(),
        browser=None if cookie else detect_default_browser(config),
    )
    if args.json:
        emit_json(True, data={"media": media.to_dict()})
        return 0

    print(f"Title:      {media.title}")
    print(f"Uploader:   {media.uploader or '-'}")
    print(f"Duration:   {media.duration or '-'}")
    print(f"Extractor:  {media.extractor or '-'}")
    print(f"Formats:    {media.format_count}")
    print(f"Thumbnail:  {media.thumbnail or '-'}")
    print(f"URL:        {media.url or args.url}")
    return 0


def command_download(args: argparse.Namespace) -> int:
    config = load_config()
    cookie = resolve_cookie(args.cookie, config)
    browser = None if cookie else detect_default_browser(config)
    output_dir = resolve_output_dir(args.out, config)
    extra_args = read_ytdlp_args()
    urls = list(args.url)
    if args.url_file:
        urls.extend(read_url_file(Path(args.url_file).expanduser()))
    urls = list(dict.fromkeys(urls))
    if not urls:
        raise DlerError("Provide a URL or use --url-file", "invalid_arguments")

    configured_mode = str(config.get("mode") or DEFAULT_MODE).strip().lower()
    mode = (
        "audio-best"
        if args.audio
        else (args.mode or configured_mode).strip().lower()
    )
    resolved_specs = {url: resolve_mode(mode, url) for url in urls}
    updates: dict[str, Any] = {}
    if args.audio or args.mode:
        updates["mode"] = mode
    if args.out:
        updates["download_dir"] = str(output_dir)
    if args.cookie:
        updates["cookie"] = cookie or ""
    if args.format:
        updates["format"] = args.format
    if updates:
        save_config(updates)
    if args.dry_run:
        media = [
            fetch_info(
                url,
                cookie_path=cookie,
                extra_ytdlp_args=extra_args,
                browser=browser,
            )
            for url in urls
        ]
        data = {
            "dry_run": True,
            "mode": mode,
            "output_dir": str(output_dir),
            "items": [item.to_dict() for item in media],
        }
        if args.json:
            emit_json(True, data=data)
        else:
            for item in media:
                print(f"{item.title}\t{item.url}")
            print(f"Dry run: no files written to {output_dir}", file=sys.stderr)
        return 0

    results: list[dict[str, Any]] = []
    failed = False
    for url in urls:
        spec = resolved_specs[url]
        command = build_download_command(
            url,
            audio=spec.audio,
            output_dir=output_dir,
            format_selector=args.format or spec.format_selector,
            audio_quality=spec.audio_quality,
            cookie_path=cookie,
            browser=browser,
            extra_ytdlp_args=extra_args,
        )
        destination = ""

        def show_line(line: str) -> None:
            nonlocal destination
            found = parse_destination_line(line)
            if found:
                destination = found
            print(line, file=sys.stderr, flush=True)

        return_code = run_streaming(command, on_line=show_line)
        results.append(
            {
                "url": url,
                "exit_code": return_code,
                "destination": destination,
                "ok": return_code == 0,
            }
        )
        if return_code != 0:
            failed = True

    data = {
        "mode": mode,
        "output_dir": str(output_dir),
        "items": results,
    }
    if args.json:
        emit_json(
            not failed,
            data=data,
            error=(
                None
                if not failed
                else {
                    "code": "download_failed",
                    "message": "One or more downloads failed",
                }
            ),
        )
    return 0 if not failed else 1


def command_play(args: argparse.Namespace) -> int:
    executable = require_binary("mpv")
    config = load_config()
    cookie = resolve_cookie(args.cookie, config)
    if args.cookie:
        save_config({"cookie": cookie or ""})
    command = [executable]
    if cookie:
        # mpv forwards this to yt-dlp, which needs Netscape format;
        # convert browser-exported JSON cookies like download/info do.
        cookie_file = prepare_cookie_file(cookie)
        command.append(f"--ytdl-raw-options=cookies={cookie_file}")
    command.extend(["--", args.url])

    if args.detach:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            raise DlerError(f"Could not start mpv: {error}", "process_error") from error
        if args.json:
            emit_json(True, data={"pid": process.pid, "url": args.url})
        return 0

    try:
        completed = subprocess.run(command, check=False)
    except OSError as error:
        raise DlerError(f"Could not start mpv: {error}", "process_error") from error
    if args.json:
        emit_json(
            completed.returncode == 0,
            data={"url": args.url, "exit_code": completed.returncode},
            error=(
                None
                if completed.returncode == 0
                else {"code": "playback_failed", "message": "mpv exited with an error"}
            ),
        )
    return completed.returncode


def command_doctor(args: argparse.Namespace) -> int:
    config = load_config()
    cookie: str | None = None
    cookie_error: str | None = None
    try:
        cookie = resolve_cookie(args.cookie, config)
    except DlerError as error:
        cookie_error = str(error)

    output_dir: Path | None = None
    output_error: str | None = None
    try:
        output_dir = resolve_output_dir(args.out, config)
    except DlerError as error:
        output_error = str(error)

    browser: str | None = None
    try:
        browser = detect_default_browser(config)
    except Exception:
        browser = None

    checks = doctor_checks(
        output_dir=output_dir,
        cookie_path=cookie,
        browser_cookie=browser,
    )
    checks.insert(
        0,
        {
            "name": "python",
            "ok": sys.version_info >= (3, 11),
            "value": sys.version.split()[0],
            "hint": "" if sys.version_info >= (3, 11) else "Python 3.11+ is required",
        },
    )
    if cookie_error:
        checks = [check for check in checks if check["name"] != "cookie_auth"]
        checks.append(
            {
                "name": "cookie_auth",
                "ok": False,
                "value": cookie or "invalid",
                "hint": cookie_error,
            }
        )
    if output_error:
        checks = [
            check for check in checks if check["name"] != "download_directory"
        ]
        checks.append(
            {
                "name": "download_directory",
                "ok": False,
                "value": args.out or "default",
                "hint": output_error,
            }
        )
    overall = all(bool(check["ok"]) for check in checks)
    data = {
        "version": __version__,
        "python": sys.version.split()[0],
        "terminal": sys.stdin.isatty() and sys.stdout.isatty(),
        "auth": "not_required (optional Netscape cookie file)",
        "checks": checks,
    }

    if args.json:
        emit_json(overall, data=data)
    else:
        print(f"dler {__version__}  Python {data['python']}")
        print(f"Auth: {data['auth']}")
        for check in checks:
            marker = "OK" if check["ok"] else "FAIL"
            hint = f"  ({check['hint']})" if check["hint"] else ""
            print(f"[{marker:4}] {check['name']}: {check['value']}{hint}")
    return 0 if overall else 1


def command_ytdlp(args: argparse.Namespace) -> int:
    executable = require_binary("yt-dlp")
    try:
        completed = subprocess.run([executable, *args.args], check=False)
    except OSError as error:
        raise DlerError(f"Could not start yt-dlp: {error}", "process_error") from error
    return completed.returncode


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    normalized = normalize_argv(raw_args)

    if normalized and normalized[0] == "ytdlp":
        args = argparse.Namespace(args=normalized[1:])
        try:
            return command_ytdlp(args)
        except KeyboardInterrupt:
            return 130
        except DlerError as error:
            print(f"dler: {error}", file=sys.stderr)
            return 127 if error.code == "missing_dependency" else 2

    parser = build_parser(normalized)
    args = parser.parse_args(normalized)
    if not hasattr(args, "handler"):
        parser.print_help()
        return 0

    try:
        return int(args.handler(args))
    except KeyboardInterrupt:
        return 130
    except DlerError as error:
        json_mode = bool(getattr(args, "json", False))
        if json_mode:
            emit_json(
                False,
                error={"code": error.code, "message": str(error)},
            )
        else:
            print(f"dler: {error}", file=sys.stderr)
        return 127 if error.code == "missing_dependency" else 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
