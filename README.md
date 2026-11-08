# dler

A yt-dlp TUI for Omarchy - download and play videos with keyboard shortcuts.

## Features

- **Play videos** directly with mpv
- **Download** video/audio in highest quality by default
- **Batch downloads** with queue management
- **Cookie import** for authenticated content
- **Live theme** following Omarchy accent colors
- **Keyboard-driven** interface

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Q` | Quit |
| `?` | Toggle shortcuts overlay |
| `Ctrl+N` | Focus URL input |
| `Ctrl+V` | Paste and fetch |
| `Space` | Play / Download |
| `Return` | Download video |
| `C` | Import cookie |

## Build

```bash
./bin/build
```

## Run

```bash
./bin/run
```

## Install

```bash
./bin/install
```

## Dependencies

- yt-dlp
- mpv
- Qt 6 (base, declarative, quickcontrols2, multimedia)

## License

MIT
