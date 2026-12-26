# dler

`dler` is a Codex-style interactive terminal UI and composable CLI for
[yt-dlp](https://github.com/yt-dlp/yt-dlp) on Omarchy. It downloads video or
audio, maintains a live queue, and provides dedicated Cookie and yt-dlp argument
editors.

## Features

- One persistent command composer on the main screen.
- Bare URL input and `/url URL` both start a download.
- Use `/quality` to choose the video or audio quality before downloading;
  Cookie, output path, URL files, playback, diagnostics, and help are also
  available through slash commands.
- Cookies are read automatically from the default browser
  (`--cookies-from-browser`); a manual Cookie file remains optional.
- `!c` / `!cookie` opens a Cookie text editor.
- `!setup` edits the raw yt-dlp arguments shared by the CLI and TUI.
- Both editors show a visible block cursor at the edit position (fixed in 0.7.3).
- The queue is keyboard-driven: `Tab` focuses it, then `p` play, `s` stop,
  `d` delete, `r` retry, `a` pause/resume all,
  `Enter` start pending.
- A centered 110-column UI layout on a fixed solid background.
- Netscape Cookie files and browser-exported JSON cookies are supported.
- Status, errors, and progress are shown outside the composer.
- Stable `--json` CLI output for scripts and coding agents.

## Dependencies

- Python 3.11+
- yt-dlp
- mpv
- ffmpeg

The source package includes `install.sh`, which detects Arch Linux,
Debian/Ubuntu, Fedora/RHEL, and openSUSE and installs the runtime dependencies
automatically. Python source is installed directly, so there is no build step:

```bash
tar -xzf dler-0.7.3-source.tar.gz
cd dler-0.7.3-source
./install.sh
dler
```

To install under `~/.local` instead of `/usr/local`:

```bash
./install.sh --user
dler
```

If dependencies are already installed, use `./install.sh --no-deps`.
The generated source archive also includes a SHA-256 checksum file.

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

## Platform support

The current release is tested on Linux (Arch Linux / Omarchy). The core CLI
logic is ordinary Python, but the TUI currently imports Unix-only `termios`,
uses process-group signaling, and ships Bash launchers. Windows support
therefore requires a compatibility layer (for example `windows-curses`),
Windows-specific process termination, and a `.cmd` or packaged entry point.
Windows is not currently listed as a supported platform.

## Main Composer

The bottom composer behaves like a compact AI command input:

```text
> [URL] https://example.com/video
```

Its mode label changes automatically:

- `[URL]` for a normal URL.
- `[COMMAND]` after `/`.
- `[ACTION]` after `!`.

The footer shows the output directory and `best video/audio` on the left, with
`/ commands · ? help · ^C quit` on the right. The status area shows only the
short form of the latest message. `/log` opens the current session's complete
log at the newest entry; use the mouse wheel, `PgUp`/`PgDn`, or `Home`/`End`
to inspect older output.

Typing a URL and pressing `Enter` starts downloading immediately with the
quality currently selected through `/quality`. A new URL does not open a
separate quality prompt. Errors and status messages never appear inside the
composer.

Typing `/` or `!` opens a selectable command palette directly above the
composer. Every row includes a command description. Use `Up` / `Down` to choose
a row and `Enter` to insert or execute it.

For `/cookie`, `/output`, and `/import`, the same popup lists matching paths as
you type, including close-match corrections for common typos. Press `Tab` to
accept a path suggestion, then `Enter` to execute the command.

Use `Up` / `Down` for command history, `Tab` to complete commands and paths,
`Ctrl+V` to paste, `Esc` to clear the composer, and `Ctrl+Q` to quit. The mouse
wheel scrolls the download list without stealing composer input.

### Download Modes

Run `/quality` to open the quality selector, or use `/quality NAME` to set a
mode directly. This is the single control for video and audio quality. The
selection persists and applies to URL input, `/import` batches, and new TUI
downloads. The default is `video-best`:

| Mode | Meaning |
|------|---------|
| `auto` | Guess per URL: best video, or MP3 for audio file links |
| `video-best` | Best video + best audio (`bv*+ba/b`) |
| `video-1080` | Up to 1080p |
| `video-720` | Up to 720p |
| `audio-best` | Best audio as MP3 quality 0 |
| `audio-high` | MP3 quality 2 |

The quality persists in the dler config and applies to new TUI downloads,
`/import` batches, and CLI downloads that do not pass `--mode` or `--audio`.

### Queue Keys

`Tab` (or `/queue`) moves focus between the composer and the queue. While the
queue is focused, the header shows `[QUEUE]` and the queue header lists the
keys:

| Key | Action |
|-----|--------|
| `↑` / `↓` or `k` / `j` | Move the selected item |
| `p` | Play the selected item with mpv |
| `s` | Stop the selected item |
| `r` | Retry the selected item |
| `a` | Pause all, or resume all when none remain pausable |
| `d` | Delete the selected item |
| `Enter` | Start all pending items |
| `Esc` / `Tab` / `q` | Back to the composer |

The main view has three stacked sections: `ACTIVE` (downloading or paused),
`QUEUED` (waiting), and `DONE` (finished). Each section has its own header and
count, with a blank gap row between sections. Only `ACTIVE` rows show a
progress bar; queued and finished rows use a plain detail line. Active rows stay
pinned, queued work gets the remaining space, and DONE stays at the bottom
instead of mixing finished items into the active list.
Hover a section and use the mouse wheel to scroll that section into view
without entering queue mode; `Up` / `Down` still edit command history. Inside
the queue, the view follows the first active or paused item so completed items
in a 100-item batch cannot hide current work. Pressing `↑` or `↓` switches to
manual inspection; leaving the queue restores automatic following. `Space` and
`a` remain available as compatibility keys for pausing.

### Cookies

dler reads cookies automatically from the default browser via yt-dlp's
`--cookies-from-browser` (firefox, chrome, chromium, brave, edge, opera,
vivaldi, whale). If a supported default browser cannot be detected, set
`DLER_BROWSER_COOKIE`, or fall back to a cookie file with `/cookie PATH` or
`!cookie`. A manual cookie file always wins over browser auto-detection.
`dler doctor` and the startup log show which cookie source is active.

If the configured Cookie file cannot be read, dler continues without it and
shows a Cookie-error message with instructions to use `/cookie PATH` or
`!cookie`.

### Layout and Theme

The TUI uses one centered column whose width is `min(terminal width, 110)`.
Wide terminals get equal side margins; terminals narrower than 110 columns use
the full width. Titles, URLs, paths, status text, the composer, and the hint bar
are measured in terminal cells, so CJK text occupies two cells and long lines
are clipped or wrapped inside the column.

The TUI uses the terminal's own background and a fixed truecolor foreground
palette. It queries the terminal with OSC 11 to choose a light or dark palette;
`BACKGROUND`, `FOREGROUND`, and `COLORFGBG` are fallbacks. Set
`DLER_TERMINAL_BACKGROUND` to override detection. Terminals without truecolor
support use the nearest xterm-256 colors.

The empty queue area shows concise starting actions. Pasted URLs are queued
immediately, then their titles are filled from metadata in the background.

Long URLs are displayed as `host/…/filename` in the context and status areas;
the complete URL remains available to the downloader.

## Slash Commands

| Command | Action |
|---------|--------|
| `/url URL` | Download a URL using the quality selected with `/quality` |
| `/cookie PATH` | Set and validate a Cookie file (overrides the browser) |
| `/cookie clear` | Remove the saved Cookie path (browser auto resumes) |
| `/output PATH` | Change the download directory |
| `/import FILE` | Import a URL-list text file |
| `/resume` | Pick a past TUI session and resume its unfinished downloads |
| `/quality [NAME]` | Choose video/audio quality; defaults to best video/audio |
| `/queue` | Focus the queue (same as `Tab`) |
| `/clear` | Clear completed, failed, and cancelled downloads |
| `/doctor` | Check dependencies, paths, and cookie source |
| `/log` | Open the complete log for the current session |
| `/help` | Show the complete command reference |
| `/quit` | Quit |

The command panel contains the eleven commands above. `/mode` is retained as a
hidden compatibility command, and `/log` opens the current session log.
Each TUI run saves its queue to `~/.local/state/dler/sessions/`, so `/resume`
can list recent sessions and continue their unfinished downloads. The
yt-dlp editor is opened with `!setup` and edits the raw arguments shared by the
TUI and CLI.

Use single quotes around paths or URLs containing spaces.

## Cookie Editor

Enter `!c` or `!cookie` in the composer to open the Cookie editor. The status
bar shows which cookie source is active (manual file, browser auto, or none).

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

## yt-dlp Arguments Editor

Enter `!setup` to edit:

```text
${XDG_CONFIG_HOME:-$HOME/.config}/dler/yt-dlp.args
```

This file contains raw yt-dlp options, not dler application settings. The same
arguments are loaded by TUI metadata requests, TUI downloads, and dler CLI
downloads. For example:

```text
--limit-rate 5M
--proxy http://127.0.0.1:7890
```

Options added to this file are appended after dler's generated format, Cookie,
and output options, so they can override those defaults. `Ctrl+S` validates the
arguments and immediately updates the top-bar preview. The top bar shows the
effective `--format`, extra yt-dlp options, Cookie option, and output option.
JSON settings from older dler versions are migrated into this raw argument file
on first read.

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
dler download "https://..." --mode audio-best --out ~/Music
dler download "https://..." --mode video-1080 --out ~/Videos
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
