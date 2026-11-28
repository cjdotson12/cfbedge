"""Drive the real app offscreen."""

from textual.widgets import DataTable

from cfbedge.tui.app import CFBEdge
from cfbedge.tui.modals import ConfirmScreen, HelpScreen
from cfbedge.tui.screens.game import GameScreen


def make_app(seeded, config, tmp_path):
    theme = tmp_path / "colors.toml"
    theme.write_text('accent = "#94a3ce"\nbackground = "#0b0d15"\n')
    return CFBEdge(config=config, db_path=seeded["path"], theme_path=theme, background=False)


async def test_board_lists_games_and_opens_detail(seeded, config, tmp_path):
    app = make_app(seeded, config, tmp_path)
    async with app.run_test(size=(160, 50)) as pilot:
        board = app.screen.query_one("#board", DataTable)
        assert board.row_count > 20
        assert app.current_theme.primary.lower() == "#94a3ce"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, GameScreen)
        prices = app.screen.query_one("#prices", DataTable)
        assert prices.row_count >= 4
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen.query_one("#board", DataTable)


async def test_screens_and_help(seeded, config, tmp_path):
    app = make_app(seeded, config, tmp_path)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("2")
        await pilot.pause()
        opps = app.screen.query_one("#opps", DataTable)
        assert opps.row_count >= 2  # the seeded arb and middle
        await pilot.press("3", "4", "5", "1")
        await pilot.pause()
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("escape")


async def test_refresh_needs_key_then_asks(seeded, config, tmp_path):
    app = make_app(seeded, config, tmp_path)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("r")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmScreen)  # no key: a notice, not a spend
        app.config.odds_api_key = "test"
        await pilot.press("r")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("n")


async def test_live_theme_switch(seeded, config, tmp_path):
    app = make_app(seeded, config, tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        path = app._theme_watcher.path
        path.write_text('accent = "#ff0000"\nbackground = "#000000"\n')
        app._check_theme()
        await pilot.pause()
        assert app.current_theme.primary.lower() == "#ff0000"


def test_clear_selection_before_first_screen(seeded, config, tmp_path):
    # In a real terminal an Input can mount before the first screen is on the
    # stack; Textual's own guard misses that case and the app used to crash.
    app = make_app(seeded, config, tmp_path)
    app.clear_selection()
