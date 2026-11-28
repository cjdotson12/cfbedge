import os
import time

from cfbedge.tui.omarchy_theme import FALLBACK, ThemeWatcher, build_theme, read_colors


def test_reads_omarchy_colors(tmp_path):
    path = tmp_path / "colors.toml"
    path.write_text('mode = "dark"\naccent = "#94a3ce"\nbackground = "#0b0d15"\nred = "nope"\n')
    colors = read_colors(path)
    assert colors["accent"] == "#94a3ce"
    assert colors["background"] == "#0b0d15"
    assert colors["red"] == FALLBACK["red"]
    theme = build_theme(colors)
    assert theme.primary == "#94a3ce" and theme.dark


def test_missing_or_broken_file_falls_back(tmp_path):
    assert read_colors(tmp_path / "nope.toml")["accent"] == FALLBACK["accent"]
    bad = tmp_path / "bad.toml"
    bad.write_text("accent = ")
    assert read_colors(bad)["accent"] == FALLBACK["accent"]


def test_watcher_sees_symlink_swap(tmp_path):
    a, b = tmp_path / "a.toml", tmp_path / "b.toml"
    a.write_text('accent = "#111111"\n')
    b.write_text('accent = "#222222"\n')
    link = tmp_path / "colors.toml"
    link.symlink_to(a)
    w = ThemeWatcher(link)
    assert w.changed()
    assert not w.changed()
    link.unlink()
    link.symlink_to(b)
    assert w.changed()
    assert read_colors(link)["accent"] == "#222222"
