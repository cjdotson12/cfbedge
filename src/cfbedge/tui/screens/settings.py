"""API keys and preferences."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, Label, Static, Switch

from cfbedge.sources import cfbd, odds_api


class SettingsScreen(Screen):
    BINDINGS = [Binding("ctrl+s", "save", "Save"), Binding("escape", "leave", "Done editing")]
    AUTO_FOCUS = "#save"

    def compose(self) -> ComposeResult:
        cfg = self.app.config
        with VerticalScroll(id="settings"):
            yield Static("Settings", classes="screen-title")
            yield Static(
                "Both keys are free. Sign up yourself; cfbedge stores them in "
                "~/.config/cfbedge/config.toml, readable only by you.",
                classes="status",
            )
            yield Label(f"The Odds API key  ·  {odds_api.SIGNUP_URL}", classes="section")
            yield Input(cfg.odds_api_key, password=True, placeholder="Odds API key", id="odds_api_key")
            yield Label(f"CollegeFootballData key  ·  {cfbd.SIGNUP_URL}", classes="section")
            yield Input(cfg.cfbd_api_key, password=True, placeholder="CFBD key", id="cfbd_api_key")
            yield Label("Bankroll for stake sizing ($)", classes="section")
            yield Input(f"{cfg.bankroll:g}", type="number", id="bankroll")
            yield Label("Flag +EV at or above (%)", classes="section")
            yield Input(f"{cfg.ev_threshold * 100:g}", type="number", id="ev_threshold")
            yield Label("Odds API credits held back for manual refreshes", classes="section")
            yield Input(str(cfg.credit_reserve), type="integer", id="credit_reserve")
            yield Label("Odds older than this many minutes are stale", classes="section")
            yield Input(str(cfg.stale_minutes), type="integer", id="stale_minutes")
            with Horizontal(classes="switch-row"):
                yield Switch(cfg.auto_refresh, id="auto_refresh")
                yield Label("Refresh odds automatically on the credit budget")
            with Horizontal(classes="switch-row"):
                yield Switch("ncaaf" in cfg.auto_leagues, id="auto_ncaaf")
                yield Label("Include college football in automatic refreshes")
            with Horizontal(classes="switch-row"):
                yield Switch("nfl" in cfg.auto_leagues, id="auto_nfl")
                yield Label("Include the NFL (the leagues split the credits)")
            with Horizontal(classes="buttons"):
                yield Button("Save (Ctrl+S)", variant="primary", id="save")
        yield Footer()

    def action_leave(self) -> None:
        # Free the number keys for switching screens again.
        self.query_one("#save", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            self.action_save()

    def action_save(self) -> None:
        cfg = self.app.config
        value = lambda i: self.query_one(f"#{i}", Input).value.strip()  # noqa: E731
        try:
            bankroll = float(value("bankroll") or cfg.bankroll)
            ev_threshold = float(value("ev_threshold") or cfg.ev_threshold * 100) / 100
            reserve = int(value("credit_reserve") or cfg.credit_reserve)
            stale = int(value("stale_minutes") or cfg.stale_minutes)
        except ValueError:
            self.app.notify("Numbers only for bankroll, threshold, reserve and stale minutes.", severity="error")
            return
        if bankroll <= 0 or ev_threshold < 0 or reserve < 0 or stale <= 0:
            self.app.notify("Bankroll and stale minutes must be positive.", severity="error")
            return
        cfg.odds_api_key = value("odds_api_key")
        cfg.cfbd_api_key = value("cfbd_api_key")
        cfg.bankroll, cfg.ev_threshold, cfg.credit_reserve, cfg.stale_minutes = bankroll, ev_threshold, reserve, stale
        cfg.auto_refresh = self.query_one("#auto_refresh", Switch).value
        cfg.auto_leagues = [l for l in ("ncaaf", "nfl") if self.query_one(f"#auto_{l}", Switch).value]
        try:
            cfg.save()
        except OSError as e:
            self.app.notify(f"Couldn't save settings: {e.strerror}", severity="error")
            return
        self.app.notify("Settings saved.")
        self.app.data_changed()
        if cfg.odds_api_key:
            self.app.action_check_credits()
