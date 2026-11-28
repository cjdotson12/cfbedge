# cfbedge

**College football and NFL odds from every major US sportsbook, side by side
in your terminal.** cfbedge finds arbitrage, +EV prices and middles, tracks
how lines move, and shows each game's team stats, kickoff weather, betting
history and player props. Every data source is free, and it follows your
[Omarchy](https://omarchy.org) theme live.

![The board: this week's games with the best spread, total and moneyline across books, signals, weather and scores](docs/screenshots/board.png)

> cfbedge is an information tool. It never places a bet. Check that sports
> betting is legal where you live, and only bet what you can afford to lose.

## What it does

- **Every book in one place.** Prices from DraftKings, FanDuel, BetMGM, Caesars, BetRivers, Bovada, BetOnline and more, refreshed automatically within the free credit budget.
- **Finds the edges for you:**
  - **Arbitrage:** two books disagree so much that betting both sides locks in a profit.
  - **+EV:** a price better than the market's own fair estimate.
  - **Middles:** two bets that can both win if the game lands in a gap.
- **Line movement.** Every price change is stored, and big moves are flagged.
- **Player props.** Every book's lines, next to how the player did in each game this season.
- **Context for each game:** team stats (EPA, SP+, FPI, Elo, talent), kickoff weather, head-to-head history and records against the spread.
- **History.** Closing lines and results back to 2013 for college and 1999 for the NFL, so you can see how teams do against the spread.
- **College football and the NFL**, switched with one key.
- **Keyboard first**, with a command line that prints JSON for scripts.

| Opportunities across both leagues | One game, every book |
|---|---|
| ![Arbs, +EV bets and middles across college and NFL games](docs/screenshots/opportunities.png) | ![Game detail: prices by book, signals, line movement](docs/screenshots/game.png) |

![Player props: every book's line next to each player's game-by-game numbers, and what the opposing defense allowed](docs/screenshots/props.png)

## Install

You need Linux (built and tested on Omarchy; macOS should work but is untested) and [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`).
On Omarchy, uv is already installed.

```sh
git clone https://github.com/cjdotson12/cfbedge.git
cd cfbedge
bin/install
```

`bin/install` puts the `cfbedge` command on your PATH. On Linux it also adds an app launcher entry. On Omarchy, cfbedge then opens from **Super+Space → cfbedge** and uses your theme. `bin/uninstall` removes both and keeps your data.

To try it without installing, run `uv run cfbedge` from the folder.

## Getting started

cfbedge works straight away with no keys: ESPN supplies the schedule, scores
and DraftKings' line, and Open-Meteo supplies the weather. Two free keys add
the rest. Each takes a minute to get.

1. **Get the keys** (email sign-up, no card):
   - [The Odds API](https://the-odds-api.com/#get-access): every book's prices. The free plan gives 500 credits a month.
   - [CollegeFootballData](https://collegefootballdata.com/key): college stats and history. 1,000 calls a month.
2. **Open cfbedge, press `5` (Settings)**, paste both keys and press **Ctrl+S**.
3. **Press `r`** to pull every book's odds for the league shown (3 credits). After that, odds refresh on their own.
4. **Press `4` (Data), then `t`** to load this season's teams and stats (about 11 CFBD calls).
5. **Press `h`** and enter `2014-2025` to load college history (about 10 calls a season).
6. **Press `l`** to switch to the NFL, then **`4`**, **`h`**, `2010-2025`. NFL history comes free from nflverse, with no key, and downloads in seconds.

Press **`?`** anywhere to see every shortcut.

## How to use it

### The board (`1`)

This week's games for the league shown. Each row has:
- **Spread:** the consensus number. "BAMA −14.5" means Alabama must win by 15 or more for a bet on Alabama to win.
- **Total:** the combined points line, for over/under bets.
- **Moneylines:** the price to simply pick the winner. −200 means you risk $200 to win $100; +170 means $100 wins $170.
- **Signals**, which point you to games worth opening:
  - **ARB:** an arbitrage is available.
  - **+EV:** a price beats the market.
  - **MID:** a middle; the number is how many points wide the gap is.
  - **MOVE:** the spread has moved 1.5 points or more.
- **Wx:** kickoff weather. Wind over about 15 mph tends to lower scoring.
- **Books:** how many sportsbooks price the game.

Use `[` and `]` to change weeks, `/` to filter by team or conference, `l` to switch leagues, and **Enter** to open a game.

### Opportunities (`2`)

Every arb, +EV price and middle on the upcoming slate, best first. Press
`a`, `e` or `m` to show or hide each kind, and `l` to show both leagues, CFB
only or NFL only.

- **ARB 1.2%**: betting both legs at the stakes shown (sized to your bankroll; set it with `b`) returns 1.2% whatever happens.
  - Arbs are rare and close within minutes. Recheck both prices at the books before you bet.
  - Books limit accounts that bet them often.
- **+EV 4.1%**: on average this bet returns 4.1% of what you stake. Any single bet still loses often.
  - The **1/4 Kelly** amount is a cautious stake size for it.
- **MIDDLE 3 pt**: for example, Alabama −14.5 at one book and Auburn +15.5 at another.
  - If Alabama wins by exactly 15, both bets win.
  - If not, one bet wins and one loses, so you're out only the books' margin (the row shows that cost).
  - Middles across 3 or 7 points in football are worth the most, because games land on those margins most often.

Anything marked **verify** is probably a stale price or a mismatched line.
Every row shows how old its prices are.

### A game (Enter)

- **Every book's prices**, with the best one in each column highlighted.
- **The signals for this game**, spelled out.
- **Line movement:** where the line opened and where it is now, the trend over your pulls (taller bars mean the home team is favored by more, or a higher total), and each book's own move.
- **Team stats** side by side, and **past meetings** with who covered.

### Player props (`p` in a game)

Each row is one player and prop type: passing yards, rushing yards, receiving yards, receptions or anytime touchdown. It shows:
- the line most books are using, where it opened, and how many other numbers are offered;
- the best over and under, and which book has each;
- any arb or +EV;
- the player's number in **every game this season**, latest first, with overs highlighted, plus the hit count and average.

The panel below lists every book's price near the line and the opponent in each game. It also shows **the other team's defense against that stat**: what it allowed in every game this season (the best player at the same position, and the team total), how often someone went over this line against it, and, for the NFL, where it ranks among all 32 defenses.

- **DraftKings' NFL lines and all the game stats are free**, and load when you open the screen.
- **Every book's props cost credits**, so they're pulled only when you press **`p`** on that screen. It asks first, then costs up to 5 credits for that game: 1 per prop type, covering all the books.
- **`f`** shows one prop type at a time.

A good hit rate alone doesn't make a bet good, because the books see the
same history. It's worth a closer look when the history and the price
disagree.

### History (`3`) and Data (`4`)

- **History:** each team's record by season, straight up, against the spread and over/under. `/` finds a team.
- **Data:** each source and its status, your remaining credits and calls, a summary of what's stored (rows per league, seasons covered and size on disk), and the activity log. From here:
  - `s` syncs the schedule;
  - `c` checks your credits (free);
  - `w` updates the weather;
  - `t` syncs this season's teams and stats;
  - `h` backfills past seasons.

## Data sources

| Source | What it gives | Cost |
|---|---|---|
| [The Odds API](https://the-odds-api.com) | Moneyline, spread and total from every US book; player props per game | Free: 500 credits a month. A whole slate is 3 credits; one game's props up to 5 |
| ESPN site API | FBS and NFL schedules, live scores, venues, DraftKings' line with its opener, DraftKings' NFL prop lines | Free, no key, unofficial |
| [CollegeFootballData](https://collegefootballdata.com) | Teams, venues, games back decades, closing lines since about 2013, team, advanced and player stats, box scores, SP+, Elo, FPI, talent | Free: 1,000 calls a month |
| [nflverse](https://github.com/nflverse) | Every NFL game since 1999 with closing lines, roof, surface and kickoff weather; team stats; every player's stats in every game | Free, no key, no limit |
| [Open-Meteo](https://open-meteo.com) | Kickoff temperature, wind, gusts and rain (16-day forecast; archive for past games) | Free, no key |

Gaps: there's no free, reliable college injury feed, and free odds history
before about 2013 is spotty. No free source has odds that change during a
game.

## How refreshes are budgeted

ESPN refreshes the slate and scores every 10 minutes (every 2 while games
are live), and the weather refreshes every 3 hours. All of that is free.

Odds API credits are shared by both leagues. One pull fetches one league's
whole slate for 3 credits. The usable credits are split evenly between the
auto-refreshed leagues that have games coming up, and each league spreads
its share across the month. Each hour carries a weight:
- the 6 hours before a kickoff count most;
- next come each league's game days: Saturdays and Friday nights for college, Sundays plus Monday and Thursday nights for the NFL;
- weekday daytime counts a little;
- nights count nothing.

A reserve (30 credits by default) is never spent automatically and stays
available for `r` and player props. Turn auto refresh off in Settings to
refresh only by hand, or turn off one league to give the other every credit.

## Keys

| Key | Where | Action |
|---|---|---|
| `1`–`5` | everywhere | Board, Opportunities, History, Data, Settings |
| `l` | everywhere | Switch league: CFB / NFL (on Opportunities: all / CFB / NFL) |
| `r` | everywhere | Refresh the shown league's odds (asks first; shows the credit cost) |
| `b` | everywhere | Set bankroll |
| `?` | everywhere | All shortcuts |
| `q` | everywhere | Quit |
| `Enter` | Board, Opportunities | Open game |
| `[` `]` | Board | Previous / next week |
| `/` | Board, History | Filter / find team (Esc to leave) |
| `a` `e` `m` | Opportunities | Show or hide arbs, +EV, middles |
| `p` | Game | Player props |
| `p` | Props | Pull every book's props (asks first) |
| `f` | Props | One prop type at a time |
| `Esc` | Game, Props, Settings | Back / stop editing |
| `s` `c` `w` `t` `h` | Data | Schedule, credits, weather, teams + stats, backfill |
| `Ctrl+S` | Settings | Save |

## Command line

Every command exits 0 on success and 1 on failure, and takes `--json`.

```sh
cfbedge                                    # open the app
cfbedge sync all                           # both leagues: schedule, odds, weather, this season's stats
cfbedge sync odds --league nfl             # one league's odds (3 credits)
cfbedge sync history --seasons 2014-2025 --weather
cfbedge sync history --league nfl --seasons 2010-2025
cfbedge arbs --json                        # also: ev, middles; --league to pick one
cfbedge props Bengals                      # a game's props next to each player's games
cfbedge props Bengals --pull               # pull every book's props first (up to 5 credits)
cfbedge status
echo "$KEY" | cfbedge config --odds-key -  # keys from stdin stay out of shell history
```

`CFBEDGE_ODDS_API_KEY` and `CFBEDGE_CFBD_API_KEY` override the config file.

## Files

- `~/.config/cfbedge/config.toml`: keys and settings (mode 600). `prop_markets` picks which prop types a props pull fetches.
- `~/.local/share/cfbedge/cfbedge.db`: SQLite, holding every price change, game, stat and forecast.
- The theme comes from `~/.local/state/omarchy/current/theme/colors.toml` and is checked every 2 seconds. Without Omarchy, a built-in dark theme is used.

## Development

```sh
bin/test        # pytest: odds math, signals, budget, parsers, theme, props, and the app driven offscreen
uv run cfbedge  # run from the checkout
```

The code is in `src/cfbedge/`:
- `sources/`: one module per data source;
- `analysis/`: odds math, arbitrage, +EV, middles, movement and props;
- `sync.py`: writes the sources into SQLite;
- `queries.py`: reads it back;
- `tui/`: the Textual app.

Tests use recorded fixtures and never touch the network.

## License

[MIT](LICENSE). Sportsbook names belong to their owners. cfbedge isn't affiliated with any sportsbook or data provider.
