# Undercut: notes for Claude Code

Hourly auction house calls for WoW Forever (US PvP Horde, house 113). Read README.md first.

## Layout
- `undercut/engine.py`: pure functions, data in and calls out. No I/O. `classify` makes the four call tabs, `raid_calls` and `cap_calls` the event tabs, `backtest` replays the buy rule on daily history. `blizzard_prices` turns Blizzard listings into Umbral-style prices; `apply_live` swaps them in.
- `undercut/state.py`: hourly snapshots (last `keep_hours`) and the call log, saved as JSON in `state/`, plus the last Umbral items and history.
- `undercut/fetch.py`: the only code that touches the network (Blizzard Game Data API, TSM public region file, Umbral Market API).
- `undercut/__main__.py`: CLI and the `run()` pipeline that writes `site/data.json`. Blizzard is the price source when `BLIZZARD_CLIENT_ID`/`BLIZZARD_CLIENT_SECRET` are set and its scan is at least as new as Umbral's. TSM's region file supplies sold per day, sale rate and average sale when at least as new as the TSM data inside Umbral's items (`engine.apply_sales`). Umbral fills in names and history. Each source has a saved copy in `state/` for when it is down.
- `site/index.html`: the whole site, one file, plain HTML/CSS/JS, no build step. It reads `data.json`.
- `config.json`: house, every rule threshold, the raid item list and the capped items.
- `.github/workflows/hourly.yml`: the hourly job. State lives on the `data` branch, force-pushed as one commit.

## Commands
- `python -m undercut all`: download and run. `python -m undercut run`: rerun on `raw/` without downloading.
- `python -m unittest discover tests`: must pass before any commit.
- `python -m http.server -d site 8000`: preview the site.

## Rules of the road
- Python standard library only. No pip packages, so the Action needs no install step.
- Prices are copper per unit everywhere (10000 = 1g). The 5% auction cut is `rules.cut`.
- Thresholds belong in `config.json`, not in code. When changing a rule, run `python -m undercut run` before and after, and report the backtest change.
- The engine must stay deterministic for a given scan, state and config. A repeated scan (same `ts`) must not add a snapshot or log calls.
- Never break the Umbral terms: keep the visible "Data by Umbral Market" link, link item names to `https://umbralmarket.com/forever/item/{id}`, at most one request per house per hour.
- Never break the TSM terms: keep the visible "Pricing data from TradeSkillMaster" link, download its file at most once per update (keep the If-Modified-Since request).
- In the site, anything from data.json is text: escape it (`esc()`) or coerce numbers (`num()`) before it goes into HTML.
- Don't commit `raw/`, `state/` or `site/data.json`.
