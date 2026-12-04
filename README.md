# Undercut

Auction house calls for **WoW Forever, US PvP Horde**. Every hour it reads the whole auction house, compares each item with its own price history, and posts what to snipe, buy, wait on and sell.

**Site:** https://mrod9997.github.io/Dominos-Terminal/

| Tab | What it means |
| --- | --- |
| Snipes | A stray listing far under value. Grab it before someone else does. |
| Buys | The whole cheap end is under value, the item sells at least 2 a day, and it has stopped falling. |
| Waiting | Cheap, but still dropping. Buy after 12 hours with no new low. |
| Sells | Running well over its normal price on real volume. Sell into it if you hold any. |
| Raid week | Consumable materials for the Dec 9 raids, with a call for each. |
| Capped | Items the Mister Graphed vendor sells at a fixed price, so the cap is the ceiling. |
| My bag | What you bought, with a sell call for each. Saved in your browser only. |
| Track record | Every call the site has made, scored 3 days later. Plus a backtest of the buy rule. |

Every tab has **Copy as TSM group**, so you can paste the list into a TSM Shopping scan in game.

## How it works

```
GitHub Actions, every hour at :50
  1. load saved state from the `data` branch     hourly snapshots, call log, last Umbral copy
  2. download every listing from Blizzard        undercut/fetch.py
  3. download names, TSM sales and history       Umbral Market
     from Umbral Market
  4. make the calls                              undercut/engine.py
  5. save state back to the `data` branch        undercut/state.py
  6. publish site/ with the new data.json        GitHub Pages
```

- **Sources.** Prices (lowest buyout, market value, quantity) come from Blizzard's own API when the `CLIENT_ID` and `CLIENT_SECRET` repository secrets are set, computed the way Umbral defines them. Umbral Market supplies what Blizzard doesn't have: item names, TSM's sales figures and daily price history. If Blizzard fails or has no keys, prices come from Umbral. If Umbral fails, the last saved copy is used with Blizzard's prices. The site says which source each hour used.

- **Value** is the median of an item's daily market value (the average of the cheapest 15% of listings) over the last 7 days. It's pulled down when the price is sliding, and capped near the 14-day value and the region's average sale price so hype doesn't count.
- **Rules** are all numbers in [`config.json`](config.json), so you can change thresholds without touching code.
- **State** keeps the last 72 hours of scans for every item that sells, plus every snipe and buy call. It lives on the `data` branch as one commit, replaced each hour, so `main` stays clean.
- Blizzard keys are optional. Without them it runs on Umbral Market alone, whose API is free and open. To add them, create a client at https://develop.battle.net/access/clients, then add its ID and secret as `CLIENT_ID` and `CLIENT_SECRET` under Settings → Secrets and variables → Actions. Running locally, set them as `BLIZZARD_CLIENT_ID` and `BLIZZARD_CLIENT_SECRET`.

## Run it yourself

Python 3.10+, no packages to install.

```bash
python -m undercut all                 # download, run, write site/data.json
python -m http.server -d site 8000     # open http://localhost:8000
python -m unittest discover tests      # tests
```

`python -m undercut run` reruns the engine on the files already in `raw/` without downloading again. It prints the counts and the backtest result, which is the quickest way to see what a rule change does.

## Working on it

1. Make a branch, change things, and run the tests.
2. Open a pull request. Tests run automatically.
3. Changing a rule? Put the backtest numbers before and after in the PR. A rule that looks clever but loses money in the backtest doesn't go in.

With Claude Code: open the repo folder and ask for what you want. `CLAUDE.md` tells it how the project fits together.

Ideas:
- Sales speed from our own hourly scans (listings that vanish between scans) instead of TSM's sold-per-day.
- Discord alerts for new snipes (a webhook URL kept as a repository secret).
- Crafting calls: Umbral's `/recipes` joined with prices, for what's worth crafting right now.
- A second house: Alliance or PvE, via `config.json`.

## Data and credit

Live listings come from Blizzard's official Game Data API. Item names, price history and sales figures come from [Umbral Market](https://umbralmarket.com/forever), which also reads Blizzard's API every hour and is the price source when Blizzard isn't available. Its sold-per-day and sale-rate figures come from TradeSkillMaster's region data. Umbral's terms, which this project keeps:

- Show a visible **"Data by Umbral Market"** link wherever prices are shown.
- Link item names to `https://umbralmarket.com/forever/item/{id}`.
- Make at most one request per house per hour, with a User-Agent that names the tool.
- Don't sell the data or republish it as your own price feed.

Undercut is a fan-made tool. It isn't made or endorsed by Blizzard, Umbral Market or TradeSkillMaster.
