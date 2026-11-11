#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DEFAULT_PREFIX="/usr/local"
PREFIX="$DEFAULT_PREFIX"
SKIP_DEPS=0
USE_SUDO=1

usage() {
    cat <<'EOF'
Install dler from the source package. Python does not require a build step.

Usage:
  ./install.sh [options]

Options:
  --user             Install under ~/.local
  --prefix PATH      Install under a custom path (implies no sudo for copying)
  --no-deps          Skip automatic dependency installation
  -h, --help         Show this help

The installer detects Arch Linux, Debian/Ubuntu, Fedora/RHEL and openSUSE.
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --user)
            PREFIX="${HOME}/.local"
            USE_SUDO=0
            ;;
        --prefix)
            if [ "$#" -lt 2 ]; then
                echo "error: --prefix requires a path" >&2
                exit 2
            fi
            PREFIX="$2"
            USE_SUDO=0
            shift
            ;;
        --no-deps)
            SKIP_DEPS=1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

run_system() {
    if [ "${EUID}" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        echo "error: installing dependencies requires root or sudo" >&2
        exit 1
    fi
}

install_dependencies() {
    if command -v pacman >/dev/null 2>&1; then
        run_system pacman -S --needed --noconfirm python yt-dlp mpv ffmpeg
    elif command -v apt-get >/dev/null 2>&1; then
        run_system apt-get update
        run_system apt-get install -y python3 yt-dlp mpv ffmpeg
    elif command -v dnf >/dev/null 2>&1; then
        run_system dnf install -y python3 yt-dlp mpv ffmpeg
    elif command -v zypper >/dev/null 2>&1; then
        run_system zypper --non-interactive install python3 yt-dlp mpv ffmpeg
    else
        echo "error: unsupported package manager" >&2
        echo "Install python3, yt-dlp, mpv and ffmpeg, then rerun with --no-deps." >&2
        exit 1
    fi
}

if [ "$SKIP_DEPS" -eq 0 ]; then
    echo "Installing runtime dependencies..."
    install_dependencies
else
    echo "Skipping dependency installation."
fi

if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "error: dler requires Python 3.11 or newer" >&2
    exit 1
fi

install_dirs() {
    if [ "$USE_SUDO" -eq 1 ] && [ "${EUID}" -ne 0 ]; then
        run_system install -d "$PREFIX/lib/dler/dler" "$PREFIX/bin"
    else
        install -d "$PREFIX/lib/dler/dler" "$PREFIX/bin"
    fi
}

copy_file() {
    local mode="$1"
    local source="$2"
    local target="$3"
    if [ "$USE_SUDO" -eq 1 ] && [ "${EUID}" -ne 0 ]; then
        run_system install -m"$mode" "$source" "$target"
    else
        install -m"$mode" "$source" "$target"
    fi
}

echo "Installing dler into $PREFIX..."
install_dirs
for source in "$SCRIPT_DIR"/dler/*.py; do
    copy_file 644 "$source" "$PREFIX/lib/dler/dler/$(basename "$source")"
done
copy_file 755 "$SCRIPT_DIR/packaging/dler-launch" "$PREFIX/bin/dler"

PYTHONPATH="$PREFIX/lib/dler" python3 -m dler --version >/dev/null
echo "Installed successfully: $PREFIX/bin/dler"
case ":${PATH}:" in
    *":$PREFIX/bin:"*) ;;
    *) echo "Add \"$PREFIX/bin\" to PATH, then run: dler" ;;
esac
