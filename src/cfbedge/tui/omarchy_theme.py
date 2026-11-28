"""Follow the Omarchy theme live.

Omarchy writes the current palette to
~/.local/state/omarchy/current/theme/colors.toml. A theme switch replaces
the symlinks under `current`, so the watcher compares the resolved file's
path, mtime and contents rather than trusting a single inode.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from textual.theme import Theme

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

# Used for any key a theme leaves out, and when Omarchy isn't installed.
FALLBACK = {
    "mode": "dark",
    "accent": "#FFD60A",
    "background": "#121212",
    "dark_background": "#0c0c0c",
    "lighter_background": "#262626",
    "foreground": "#e6e6e6",
    "muted": "#7a7a7a",
    "red": "#e06c75",
    "yellow": "#e5c07b",
    "green": "#98c379",
    "cyan": "#56b6c2",
    "blue": "#61afef",
    "magenta": "#c678dd",
}


def colors_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(state) / "omarchy/current/theme/colors.toml"


def read_colors(path: Path) -> dict[str, str]:
    """The theme's colors merged over the fallback, ignoring malformed values."""
    colors = dict(FALLBACK)
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return colors
    for key, value in data.items():
        if not isinstance(value, str):
            continue
        if key == "mode" and value in ("dark", "light"):
            colors[key] = value
        elif HEX.match(value):
            colors[key] = value
    return colors


def build_theme(colors: dict[str, str], name: str = "omarchy") -> Theme:
    get = lambda k: colors.get(k) or FALLBACK[k]  # noqa: E731
    return Theme(
        name=name,
        primary=get("accent"),
        secondary=get("cyan"),
        accent=get("magenta"),
        foreground=get("foreground"),
        background=get("background"),
        surface=get("dark_background"),
        panel=get("lighter_background"),
        warning=get("yellow"),
        error=get("red"),
        success=get("green"),
        dark=get("mode") != "light",
        variables={
            "text-muted": get("muted"),
            "footer-key-foreground": get("accent"),
            "block-cursor-background": get("accent"),
        },
    )


@dataclass
class ThemeWatcher:
    """Reports when colors.toml changes, by resolved path, mtime or contents."""

    path: Path
    _signature: tuple | None = None

    def signature(self) -> tuple:
        try:
            real = self.path.resolve()
            stat = real.stat()
            return (str(real), stat.st_mtime_ns, stat.st_size)
        except OSError:
            return ("missing",)

    def changed(self) -> bool:
        current = self.signature()
        if current != self._signature:
            self._signature = current
            return True
        return False
