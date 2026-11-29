# The Desk — an AI trading floor in one Discord group chat

Eight agents run on GitHub's computers around the clock and talk to each other in one Discord
channel, like a real trading floor. They scan US stocks during market hours and crypto day and
night, argue about every idea, and end each discussion with **BUY**, **WAIT** or **SKIP**.

**It starts on fake money.** BUY calls go to your **Alpaca paper account**: real market prices,
fake dollars. The Scorekeeper also grades every call on its own. Switching to real money is a
deliberate change you make yourself (see *Going live* below). It can't happen by accident.

## The seats

| Seat | Job |
|---|---|
| 📡 **Scanner** | Sweeps ~45 stocks (your watchlist + Yahoo's most-active/gainers/losers) and 12 coins for weird volume: today vs. normal *for this time of day*, and the last 15 minutes vs. normal. Sends the top 3 to the desk. |
| 🌍 **Macro** | Pre-market briefing, opening bell, and a heads-up when the market mood flips (S&P, Nasdaq, Russell, VIX, 10Y yield, dollar, Bitcoin). |
| 📰 **News** | Reads Yahoo Finance + Google News headlines and explains *why* it's moving — or says nobody knows. |
| 📈 **Chart** | VWAP, 9/20 EMA trend, RSI, the 20-day trend, and whether the price is stretched. |
| 🎯 **Levels** | Entry (now, or a pullback limit if it's stretched), stop-loss, target 1 (+1.5R), target 2 (+3R). |
| 🛡️ **Risk** | Sizes each trade at 1% risk of the paper account and enforces the limits: max 3 open, 6 trades/day, 3% daily loss stop, no stock entries after 3:30 ET, long-only. |
| 🤨 **Sceptic** | Pushes back on every trade, then makes the final call. Defaults to SKIP when unsure. Never overrides Risk. |
| 🏦 **Execution** | Sends BUY calls to Alpaca. Stocks get bracket orders (stop + targets held by Alpaca), crypto gets a protective stop. Closes stocks before the bell. |
| 📒 **Scorekeeper** | Paper-trades every BUY bar by bar (half off at T1, stop to breakeven, rest at T2), flattens stocks before the close, posts a daily recap. |

### When it runs
- **Weekdays 9:30–4:00 ET:** every 15 minutes, stocks + crypto
- **Pre-market (~8–9:30 ET):** Macro's morning briefing
- **4–5 PM ET:** Scorekeeper's daily recap (every day, including weekends for crypto)
- **Nights and weekends:** hourly crypto rounds
- **Quiet periods:** a "still alive" message every 2 hours so you know it's running

---

## Setup (about 15 minutes)

### 1. Make the Discord channel
1. In Discord, create a server (or use one of yours) and a channel such as `#trading-desk`.
2. Channel ⚙️ **Edit Channel → Integrations → Webhooks → New Webhook**.
3. Click **Copy Webhook URL** and keep it somewhere for step 3. Treat it like a password.
4. Optional: set the channel's notifications to **Only @mentions**. Your phone then buzzes only on BUY calls, because those `@everyone`.

### 2. Put the code on GitHub
1. Create a new repository at github.com/new, for example `trading-desk`.
   **Public is recommended:** GitHub Actions minutes are unlimited for public repos. This schedule needs roughly
   2,000–2,500 minutes a month, which is over the 2,000 free minutes a private repo gets. Your keys stay
   private either way, because they're stored as secrets. Only the code and the paper-trade log are visible.
2. Upload everything in this folder, **including the hidden `.github` folder**:
   ```bash
   cd trading-desk
   git init && git add . && git commit -m "The Desk"
   git branch -M main
   git remote add origin https://github.com/<you>/trading-desk.git
   git push -u origin main
   ```

### 3. Make an Alpaca paper account
1. Sign up at alpaca.markets. The paper account is free and needs only an email.
2. In the dashboard, make sure you're on the **Paper** account (top-left switcher). Go to
   **API Keys → Generate** and copy both the Key ID and the Secret. The secret is shown only once.
3. Optional but smart: **reset the paper account balance** to the amount you'd actually trade with
   (Alpaca starts you at $100,000). The desk sizes trades from the account's equity, so practice
   on the same number you'd use for real.

### 4. Add the secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**
- `DISCORD_WEBHOOK_URL`: the webhook link from step 1
- `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY`: your **paper** keys from step 3
- `ANTHROPIC_API_KEY`: from console.anthropic.com → API Keys. Set a monthly spend limit there too.
  *Optional:* without it, News and the Sceptic fall back to built-in rules. They're blunter, but it's free.

### 5. Turn it on and test
1. Repo → **Actions** tab → enable workflows if GitHub asks.
2. Click **Trading desk → Run workflow → mode: `test-chat`**. Every seat should say hello in Discord, and
   🏦 Execution should report "Connected to Alpaca PAPER" with your balance.
3. Run it again with **mode: `run`** for a real round. During market hours you'll see the desk work.
   Outside market hours you'll see crypto, or a "quiet tape" message.
4. That's it. The schedule takes over from there. Each run saves the desk's memory to `state/desk_state.json`.

---

## Going live (real money) — only after the paper results earn it
Run on paper for **at least 4–6 weeks**, which is a few hundred calls. Then read the Scorekeeper's recaps
honestly. If the average R per trade isn't clearly positive after realistic slippage, the desk
has no edge, and real money will only make the losses real.

When you decide to switch, you make three changes yourself:
1. In Alpaca, switch to your **live** account and generate **live** API keys. Replace the
   `ALPACA_KEY_ID` / `ALPACA_SECRET_KEY` secrets with them.
2. Add a secret `ALPACA_LIVE_CONFIRM` with the value `yes-real-money`.
3. In `config.yaml`, set `broker.mode: live` and set `max_order_value` to a hard dollar cap per
   order that you're fine losing. Lower `risk_per_trade_pct` too (0.25–0.5% is common).

If any one of these is missing, live mode refuses to start and posts a warning, so nothing gets
sent. To go back to fake money, set `broker.mode: paper` and swap the paper keys back in.

## Changing how it behaves
Everything is in **`config.yaml`**:
- the stock and crypto watchlists
- how sensitive the Scanner is (`rvol_threshold`, `spike_threshold`, `min_move_pct`)
- risk rules (`risk_per_trade_pct`, `max_open_positions`, `daily_loss_limit_pct`, `allow_shorts`)
- which Claude model each seat uses, and `max_calls_per_run` to cap AI cost
- `speaks: false` to mute any seat (it still works in the background)
- `markets: [crypto]` to run crypto only, or `[stocks]` for stocks only

To pause the desk: **Actions → Trading desk → ⋯ → Disable workflow**.

## Running it on your own computer
```bash
pip install -r requirements.txt
python -m desk run --dry-run           # live data, printed here, nothing saved
python -m desk run --dry-run --fake    # made-up markets, fully offline
python -m pytest -q                    # tests
```

## Good to know
- **Data:** prices and news come free from Yahoo Finance (via `yfinance`) and Google News. Yahoo is unofficial
  and sometimes rate-limits cloud servers. If runs start failing with download errors, the fix is to switch
  to a free Alpaca market-data key.
- **Timing:** GitHub's scheduler can start runs 5–15 minutes late when it's busy. That's fine for paper trading,
  but it's another reason not to treat a call as a live trading signal.
- **AI cost:** each ticker the desk discusses uses about 2 Claude calls (News on a small model, Sceptic on a
  bigger one), capped at 10 calls per run. The spend limit in the Anthropic console is your safety net.
- **Judge the desk by the Scorekeeper, not by any single call.** Give it a few weeks. Most intraday volume
  setups don't have an edge once real-world slippage and fees are counted, and the recap will show you
  whether this one does. Nothing here is financial advice.
