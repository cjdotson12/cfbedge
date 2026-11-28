"""Small modal screens: help, confirm, single-value input."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

SHORTCUTS = [
    ("Everywhere", ""),
    ("1", "Board: this week's games"),
    ("2", "Opportunities: arbitrage, +EV, middles"),
    ("3", "History: team ATS and over/under records"),
    ("4", "Data: sources, credits, sync and backfill"),
    ("5", "Settings: API keys and bankroll"),
    ("l", "Switch league: college football / NFL"),
    ("r", "Refresh odds for the league shown (asks first; costs credits)"),
    ("b", "Set bankroll for stake sizing"),
    ("?", "This help"),
    ("q", "Quit"),
    ("Board", ""),
    ("Enter", "Open game"),
    ("[  ]", "Previous / next week"),
    ("/", "Filter by team or conference (Esc clears)"),
    ("Opportunities", ""),
    ("a  e  m", "Show or hide arbs, +EV, middles"),
    ("l", "Show all leagues, CFB only, or NFL only"),
    ("Enter", "Open game"),
    ("Game", ""),
    ("p", "Player props for this game"),
    ("Esc", "Back"),
    ("Props", ""),
    ("p", "Pull every book's props (asks first; 1 credit per prop type)"),
    ("f", "Show one prop type, or all"),
    ("Data", ""),
    ("s", "Sync schedule and scores (ESPN, free)"),
    ("c", "Check Odds API credits (free)"),
    ("w", "Update kickoff weather (Open-Meteo, free)"),
    ("t", "Sync this season's teams and stats (CFB: CFBD; NFL: nflverse)"),
    ("h", "Backfill past seasons (CFB: CFBD; NFL: nflverse, free)"),
]


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,question_mark,q", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with Vertical(id="help", classes="dialog"):
            yield Label("Keyboard shortcuts", classes="dialog-title")
            lines = []
            for key, text in SHORTCUTS:
                if not text:
                    lines.append(f"\n[b $primary]{key}[/]")
                else:
                    lines.append(f"  [b $secondary]{key:<9}[/] {text}")
            yield Static("\n".join(lines).lstrip("\n"))
            yield Label("Esc to close", classes="muted")


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("y,enter", "yes", "Yes"), Binding("n,escape", "no", "No")]

    def __init__(self, title: str, message: str):
        super().__init__()
        self.title_text = title
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="dialog-title")
            yield Static(self.message)
            with Horizontal(classes="buttons"):
                yield Button("Yes (y)", variant="primary", id="yes")
                yield Button("No (n)", id="no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class InputScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, value: str = "", placeholder: str = "", help_text: str = ""):
        super().__init__()
        self.title_text = title
        self.value = value
        self.placeholder = placeholder
        self.help_text = help_text

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="dialog-title")
            if self.help_text:
                yield Static(self.help_text, classes="muted")
            yield Input(value=self.value, placeholder=self.placeholder)
            yield Label("Enter to save, Esc to cancel", classes="muted")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())

    def action_cancel(self) -> None:
        self.dismiss(None)
