"""Fixed terminal palette for dler's rendering layer."""
from __future__ import annotations

import os
import re


Rgb = tuple[int, int, int]

BACKGROUND: Rgb = (0x14, 0x17, 0x1B)
TEXT: Rgb = (0xF2, 0xF3, 0xF5)
DIM: Rgb = (0xB6, 0xBC, 0xC4)
RULE: Rgb = (0x4A, 0x50, 0x59)
SELECTION_LIST: Rgb = (0x23, 0x2A, 0x33)
SELECTION_QUEUE: Rgb = (0x1B, 0x20, 0x27)
PROGRESS_TODO: Rgb = (0x5A, 0x62, 0x6C)
ACCENT: Rgb = (0xFF, 0xB0, 0x5C)
SUCCESS: Rgb = (0x95, 0xE3, 0xA0)
ERROR: Rgb = (0xFF, 0x8D, 0x87)

DARK_ROLE_RGB: dict[str, Rgb] = {
    "bg": BACKGROUND,
    "text": TEXT,
    "dim": DIM,
    "rule": RULE,
    "selection_list": SELECTION_LIST,
    "selection_queue": SELECTION_QUEUE,
    "progress_todo": PROGRESS_TODO,
    "accent": ACCENT,
    "success": SUCCESS,
    "error": ERROR,
    "selection_text": TEXT,
    "selection_dim": DIM,
    "selection_accent": ACCENT,
    "selection_success": SUCCESS,
    "selection_error": ERROR,
    "selection_progress_todo": PROGRESS_TODO,
}

_ANSI_RGB: tuple[Rgb, ...] = (
    (0, 0, 0),
    (128, 0, 0),
    (0, 128, 0),
    (128, 128, 0),
    (0, 0, 128),
    (128, 0, 128),
    (0, 128, 128),
    (192, 192, 192),
    (128, 128, 128),
    (255, 0, 0),
    (0, 255, 0),
    (255, 255, 0),
    (0, 0, 255),
    (255, 0, 255),
    (0, 255, 255),
    (255, 255, 255),
)


def _distance(left: Rgb, right: Rgb) -> int:
    red, green, blue = (
        left[0] - right[0],
        left[1] - right[1],
        left[2] - right[2],
    )
    # The eye is most sensitive to green, then red, then blue.
    return red * red * 30 + green * green * 59 + blue * blue * 11


def nearest_xterm_color(rgb: Rgb) -> int:
    """Return the closest xterm 256-color index for an RGB value."""
    target = tuple(max(0, min(255, channel)) for channel in rgb)
    levels = (0, 95, 135, 175, 215, 255)
    cube = min(
        (
            (
                16 + 36 * red + 6 * green + blue,
                (levels[red], levels[green], levels[blue]),
            )
            for red in range(6)
            for green in range(6)
            for blue in range(6)
        ),
        key=lambda item: _distance(item[1], target),
    )
    gray_index = max(
        0,
        min(23, round((sum(target) / 3 - 8) / 10)),
    )
    gray_value = 8 + gray_index * 10
    gray = (232 + gray_index, (gray_value, gray_value, gray_value))
    ansi = min(
        enumerate(_ANSI_RGB),
        key=lambda item: _distance(item[1], target),
    )
    return min((cube, gray, ansi), key=lambda item: _distance(item[1], target))[0]


def basic_curses_color(rgb: Rgb) -> int:
    """Return the closest ANSI color index for terminals below 256 colors."""
    return min(
        range(16),
        key=lambda index: _distance(_ANSI_RGB[index], rgb),
    )


LIGHT_ROLE_RGB: dict[str, Rgb] = {
    "bg": (0xFE, 0xF7, 0xF2),
    "text": (0x1E, 0x23, 0x29),
    "dim": (0x62, 0x6A, 0x74),
    "rule": (0xC7, 0xCC, 0xD2),
    "selection_list": (0xEC, 0xE4, 0xDC),
    "selection_queue": (0xF2, 0xEC, 0xE7),
    "progress_todo": (0xAA, 0xB0, 0xB8),
    "accent": (0xB8, 0x66, 0x18),
    "success": (0x2E, 0x7D, 0x46),
    "error": (0xB8, 0x3D, 0x38),
    "selection_text": (0x1E, 0x23, 0x29),
    "selection_dim": (0x62, 0x6A, 0x74),
    "selection_accent": (0xB8, 0x66, 0x18),
    "selection_success": (0x2E, 0x7D, 0x46),
    "selection_error": (0xB8, 0x3D, 0x38),
    "selection_progress_todo": (0xAA, 0xB0, 0xB8),
}


def parse_hex_color(value: str | None) -> Rgb | None:
    if not value:
        return None
    raw = value.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(character * 2 for character in raw)
    if len(raw) != 6:
        return None
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return None


def is_light_color(rgb: Rgb) -> bool:
    luminance = (
        rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722
    )
    return luminance > 127.5


def terminal_background(env: dict[str, str] | None = None) -> Rgb | None:
    values = os.environ if env is None else env
    for name in ("DLER_TERMINAL_BACKGROUND", "BACKGROUND"):
        rgb = parse_hex_color(values.get(name))
        if rgb is not None:
            return rgb
    colorfgbg = values.get("COLORFGBG", "")
    if colorfgbg:
        try:
            index = int(colorfgbg.split(";")[-1])
        except ValueError:
            return None
        if 0 <= index < len(_ANSI_RGB):
            return _ANSI_RGB[index]
    foreground = parse_hex_color(values.get("FOREGROUND"))
    if foreground is not None:
        return BACKGROUND if is_light_color(foreground) else LIGHT_ROLE_RGB["bg"]
    return None


_OSC_BACKGROUND_RE = re.compile(
    rb"\x1b\]11;rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/"
    rb"([0-9a-fA-F]{1,4})(?:\x07|\x1b\\)"
)


def parse_osc_background(data: bytes) -> Rgb | None:
    match = _OSC_BACKGROUND_RE.search(data)
    if not match:
        return None
    channels = []
    for raw in match.groups():
        value = int(raw, 16)
        maximum = (1 << (4 * len(raw))) - 1
        channels.append(round(value * 255 / maximum))
    return channels[0], channels[1], channels[2]


def palette_for_background(
    rgb: Rgb | None,
) -> dict[str, Rgb]:
    return LIGHT_ROLE_RGB if rgb is not None and is_light_color(rgb) else DARK_ROLE_RGB


ROLE_RGB = palette_for_background(terminal_background())
