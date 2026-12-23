# Undercut

Auction house calls for **WoW Forever, US PvP Horde**. Every hour it reads the whole auction house, compares each item with its own price history, and posts what to snipe, buy, wait on and sell.

**Site:** https://mrod9997.github.io/Dominos-Terminal/

| Tab | What it means |
| --- | --- |
| Snipes | A stray listing far under value. Grab it before someone else does. |
| Buys | The whole cheap end is under value, the item sells at least once a day, it has stopped falling, and listings are back near normal. |
| Waiting | Cheap, but still dropping or sellers are still dumping. Turns into a buy after 12 hours with no new low and listings back within 30% of their 7-day normal. |
| Sells | Running well over its normal price on real volume. Sell into it if you hold any. |
| Weekly | Items that are reliably cheap on the weekend and dear midweek: buy price, sell price, and how many recent weeks it worked. |
| Raid week | Consumable materials for the Dec 9 raids, with a call for each. |
| Capped | Items the Mister Graphed vendor sells at a fixed price, so the cap is the ceiling. |
| My bag | What you bought, with a sell call for each. Saved in your browser only. |
| Track record | Every call the site has made, scored 3 days later, with buys and snipes scored separately. Weekly picks are saved and scored too. Plus backtests of the buy rule and the weekly picks. |

Every tab has **Copy as TSM group**, so you can paste the list into a TSM Shopping scan in game.

## How it works

```
GitHub Actions, every hour at :50
  1. load saved state from the `data` branch     hourly snapshots, call log, last Umbral and TSM copies
  2. download every listing from Blizzard        undercut/fetch.py
  3. download TSM's region file if it changed    sales per day, sale rate, average sale
  4. download names and history from Umbral      once per hour at most
  5. make the calls                              undercut/engine.py
  6. save state back to the `data` branch        undercut/state.py
  7. publish site/ with the new data.json        GitHub Pages
```

- **Sources.** Prices (lowest buyout, market value, quantity) come from Blizzard's own API when the `CLIENT_ID` and `CLIENT_SECRET` repository secrets are set, computed the way Umbral defines them. Sales figures (sold per day, sale rate, average sale price) come from TradeSkillMaster's free public region file, fetched only when TSM publishes a new one (about daily). Umbral Market supplies item names and daily price history, and is the backup for prices and sales figures. If Blizzard fails or has no keys, prices come from Umbral. If Umbral or TSM fails, the last saved copy is used. The site says which source each hour used.

- **Value** is the median of an item's daily market value (the average of the cheapest 15% of listings) over the last 7 days. It's pulled down when the price is sliding, and capped near the 14-day value and the region's average sale price so hype doesn't count.
- **Sales speed** comes from our own hourly Blizzard scans once an item has 24 hours of them: units that leave the house between two scans count as sold, except listings about to expire and ones priced far over market (mostly sellers cancelling to repost). Until then it's TSM's region figure. The board says which.
- **Resale check.** A snipe, buy or wait is only called if what you buy can resell within 3 days, queued behind every unit already listed under its value.
- **Ranking.** Calls are sorted by expected gold per day: profit per unit after the 5% cut, times units, divided by days to sell. Listing deposits are left out, since they're refunded when an item sells.
- **Rules** are all numbers in [`config.json`](config.json), so you can change thresholds without touching code. `python -m undercut tune` tries a grid of them on the earlier part of the history and checks each on the later days it never saw; it changes nothing.
- **State** keeps the last 72 hours of scans for every item that sells, plus every snipe and buy call. It lives on the `data` branch as one commit, replaced each hour, so `main` stays clean.
- Blizzard keys are optional. Without them it runs on Umbral Market alone, whose API is free and open. To add them, create a client at https://develop.battle.net/access/clients, then add its ID and secret as `CLIENT_ID` and `CLIENT_SECRET` under Settings → Secrets and variables → Actions. Running locally, set them as `BLIZZARD_CLIENT_ID` and `BLIZZARD_CLIENT_SECRET`.

## Run it yourself

Python 3.10+, no packages to install.

```bash
python -m undercut all                 # download, run, write site/data.json
python -m http.server -d site 8000     # open http://localhost:8000
python -m unittest discover tests      # tests
```

`python -m undercut run` reruns the engine on the files already in `raw/` without downloading again. It prints the counts and the backtest result, which is the quickest way to see what a rule change does. `python -m undercut tune` reads the same files and prints how each threshold combination in `config.json`'s `tune.grid` did on training days and on held-out test days. Trust the test columns, and only when they have a real number of trades.

## Working on it

1. Make a branch, change things, and run the tests.
2. Open a pull request. Tests run automatically.
3. Changing a rule? Put the backtest numbers before and after in the PR. A rule that looks clever but loses money in the backtest doesn't go in.

With Claude Code: open the repo folder and ask for what you want. `CLAUDE.md` tells it how the project fits together.

Ideas:
- Discord alerts for new snipes (a webhook URL kept as a repository secret).
- Crafting calls: Umbral's `/recipes` joined with prices, for what's worth crafting right now.
- A second house: Alliance or PvE, via `config.json`.

## Data and credit

Live listings come from Blizzard's official Game Data API. Sales figures come from [TradeSkillMaster's public pricing data](https://tradeskillmaster.com/public-data), credited on the site as "Pricing data from TradeSkillMaster" and downloaded at most once per update, as its terms ask. Item names and price history come from [Umbral Market](https://umbralmarket.com/forever), which also reads Blizzard's API every hour and passes on TSM's figures, and is the backup when Blizzard or TSM isn't available. Umbral's terms, which this project keeps:

- Show a visible **"Data by Umbral Market"** link wherever prices are shown.
- Link item names to `https://umbralmarket.com/forever/item/{id}`.
- Make at most one request per house per hour, with a User-Agent that names the tool.
- Don't sell the data or republish it as your own price feed.

TradeSkillMaster's terms: credit "Pricing data from TradeSkillMaster" with a link wherever the data is shown, download each file at most once per update, and don't resell or bulk-republish the data.

Undercut is a fan-made tool. It isn't made or endorsed by Blizzard, Umbral Market or TradeSkillMaster.
