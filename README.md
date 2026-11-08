# dler

`dler` is a Codex-style interactive terminal UI and composable CLI for
[yt-dlp](https://github.com/yt-dlp/yt-dlp) on Omarchy. It downloads video or
audio, maintains a live queue, and provides dedicated Cookie and yt-dlp setup
editors.

## Features

- One persistent command composer on the main screen.
- Bare URL input and `/url URL` both start a download.
- Slash commands for Cookie, output path, URL files, playback, queue control,
  diagnostics, and help.
- `!c` opens a Cookie text editor.
- `!setup` opens a yt-dlp argument editor.
- Netscape Cookie files and browser-exported JSON cookies are supported.
- Status, errors, and progress are shown outside the composer.
- Stable `--json` CLI output for scripts and coding agents.

## Dependencies

- Python 3.11+
- yt-dlp
- mpv
- ffmpeg

On Arch Linux:

```bash
sudo pacman -S python yt-dlp mpv ffmpeg
```

## Run

```bash
./bin/run
./bin/run "https://www.bilibili.com/video/BV..."
```

Install the development command on `PATH`:

```bash
make install-local
dler --help
```

## Main Composer

The bottom composer behaves like a compact AI command input:

```text
> [URL] https://example.com/video
```

Its mode label changes automatically:

- `[URL]` for a normal URL.
- `[COMMAND]` after `/`.
- `[ACTION]` after `!`.

Below the composer, one compact line shows the download output directory and
the default best video/audio quality. Status messages are color-coded
independently: cyan for information, green for success, yellow for warnings,
and red for errors.

Typing a URL and pressing `Enter` downloads it immediately. Errors and status
messages appear in the separate `Status` section above the queue, never inside
the composer.

Typing `/` or `!` opens a selectable command palette directly above the
composer. Every row includes a command description. Use `Up` / `Down` to choose
a row and `Enter` to insert or execute it.

For `/cookie`, `/output`, and `/import`, the same popup lists matching paths as
you type, including close-match corrections for common typos. Press `Tab` to
accept a path suggestion, then `Enter` to execute the command.

Use `Up` / `Down` for command history, `Tab` to complete commands and paths,
`Ctrl+V` to paste, `Esc` to clear the composer, and `Ctrl+Q` to quit.

A bare URL uses the best automatic quality: `bv*+ba/b` for video and
`ba/b` plus MP3 quality `0` for audio URLs. If the configured Cookie cannot be
read, dler continues the download without it and shows a Cookie-error message
with instructions to use `/cookie PATH` or `!c`.

The empty queue area shows concise starting actions. dler does not render audio
or video previews, so importing a large URL list keeps the space focused on
queue progress and configuration.

Long URLs are displayed as `host/…/filename` in the context and status areas;
the complete URL remains available to the downloader.

## Slash Commands

| Command | Action |
|---------|--------|
| `/url URL` | Start a video/audio download |
| `/cookie PATH` | Set and validate a Cookie file |
| `/cookie clear` | Remove the saved Cookie path |
| `/output PATH` | Change the download directory |
| `/import FILE` | Import a URL-list text file |
| `/video [URL]` | Download as video |
| `/audio [URL]` | Download as MP3 audio |
| `/play [URL]` | Play with mpv |
| `/start` | Start pending queue items |
| `/clear` | Clear completed, failed, and cancelled items |
| `/cancel [ID/INDEX]` | Cancel a queue item |
| `/retry [ID/INDEX]` | Retry a queue item |
| `/select INDEX` | Select a queue item |
| `/setup` | Open the yt-dlp setup editor |
| `/doctor` | Check dependencies and paths |
| `/status` | Show queue and configuration status |
| `/help` | Show the complete command reference |
| `/quit` | Quit |

Use single quotes around paths or URLs containing spaces.

## Cookie Editor

Enter `!c` in the composer to open the Cookie editor.

- Cookie files can be Netscape `cookies.txt` files or JSON exports containing
  `domain`, `name`, `value`, `path`, `secure`, and related fields.
- JSON cookies are validated and converted to a private Netscape cache file for
  yt-dlp automatically.
- The status message reports the parsed format and cookie count, for example
  `Cookie configured: JSON · 24 cookies`.
- `Ctrl+S` saves and validates. `Esc` returns to the main screen. If there are
  unsaved changes, press `Esc` twice to discard them.
- Saved Cookie paths persist in the dler config.

The main screen's `/cookie PATH` command validates and activates a file without
opening the editor.

## yt-dlp Setup Editor

Enter `!setup` to edit:

```text
${XDG_CONFIG_HOME:-$HOME/.config}/dler/yt-dlp.args
```

Write one yt-dlp option group per line, for example:

```text
# Optional global yt-dlp arguments.
--limit-rate 5M
--proxy http://127.0.0.1:7890
```

Lines beginning with `#` and empty lines are ignored. `Ctrl+S` validates and
activates the arguments for metadata requests and downloads.

## URL Text Files

Use `/import PATH` or the CLI option below to import UTF-8 text files with one
HTTP(S) URL per line. Empty lines and lines beginning with `#` are ignored.
Imported URLs enter the queue immediately, with up to three active downloads.

See [`examples/urls.txt`](examples/urls.txt).

## CLI

```bash
# Check dependencies, Python, commands, and output directory.
dler doctor
dler doctor --json

# Read normalized metadata.
dler info "https://..." --json

# Download directly.
dler download "https://..." --out ~/Videos
dler download "https://..." --audio --out ~/Music
dler download --url-file ./examples/urls.txt --out ~/Videos
dler download "https://..." --dry-run --json

# Play.
dler play "https://..."
dler play "https://..." --detach

# Raw yt-dlp escape hatch.
dler ytdlp -F "https://..."
```

## JSON Contract

Commands with `--json` write one JSON object to stdout. Progress and diagnostics
go to stderr.

Success:

```json
{
  "schema_version": 1,
  "ok": true,
  "data": {},
  "error": null
}
```

Error:

```json
{
  "schema_version": 1,
  "ok": false,
  "data": null,
  "error": {
    "code": "invalid_cookie_json",
    "message": "Invalid cookie JSON"
  }
}
```

The raw `dler ytdlp ...` command intentionally inherits yt-dlp's own output.

## Development

```bash
./bin/build
./bin/test
```

Build and install the Arch package:

```bash
./bin/install
```

## License

MIT
