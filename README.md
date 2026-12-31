# 📈 Sentiment Trading Alpha

**Turn news headlines into trade insights using AI — automatically.**

Sentiment Trading Alpha reads financial news, understands what it means using artificial intelligence, and helps you make informed trading decisions. It analyzes geopolitical events, economic data, SEC EDGAR filings, and market sentiment to generate buy/sell/hold recommendations for popular ETFs like SPY, QQQ, USO, and crypto funds.

> ⚠️ **Important:** This is experimental software for educational purposes. It is NOT financial advice. Trading involves risk — especially with leveraged ETFs.


---

## 🎯 What Does It Actually Do?

Imagine having a research assistant that:
- **Monitors the news 24/7** — Scans hundreds of financial news sources automatically
- **Understands the context** — Uses AI to figure out if news is bullish, bearish, or neutral
- **Connects the dots** — Combines news with economic data (interest rates, oil inventories, etc.) and SEC EDGAR filings
- **Gives you clear signals** — Tells you BUY, SELL, or HOLD with a confidence level
- **Tests strategies safely** — Simulates trades with fake money so you can learn without risk
- **Unified News View** — Browse all RSS articles, Truth Social posts, and EDGAR filings in one place

### Example Output
```
📰 News: "OPEC announces surprise production cuts"
   ↓ AI Analysis
💡 Signal: BUY USO (Oil ETF)
   Confidence: HIGH (85%)
   Reasoning: Production cuts typically drive oil prices up
   Suggested Leverage: 2x (UCO)
```

---

## 🤔 Why Would You Want This?

### You might want this tool if:
- ✅ You want to understand how world events affect markets
- ✅ You're tired of missing trades because you can't watch the news all day
- ✅ You want to test trading ideas without risking real money
- ✅ You're curious about using AI for market analysis
- ✅ You want to learn about sentiment-based trading strategies

### This is NOT for you if:
- ❌ You want a "get rich quick" automated trading bot
- ❌ You're looking for guaranteed profits (nothing can do that!)
- ❌ You don't want to understand the reasoning behind trades
- ❌ You plan to use it with real money without thorough testing of your LLM choices, news sources, etc.

---

## 🚀 Quick Start (Choose Your Path)

### Path 1: Simple Local Setup (Free, Private)
**Best if:** You want to try it out privately on your own computer

**What you need:**
- A computer (Windows or Mac)
- About 10 minutes
- Internet connection

**Steps:**
1. **Download the software** (instructions below)
2. **Install Ollama** (free AI that runs on your computer) — keeps your data private
3. **Click start** — that's it!

[Detailed instructions below ↓](#option-a-local-setup-private-free)

---

### Path 2: Cloud Setup with Docker (Easier, More Powerful)
**Best if:** You want the easiest setup or don't want to run AI on your own computer

**What you need:**
- A computer (Windows, Mac, or Linux)
- Docker Desktop (free)
- An API key from a cloud AI provider (OpenAI, OpenRouter, etc.) — costs vary

**Steps:**
1. **Install Docker** (one-time setup)
2. **Get an API key** from a cloud AI provider
3. **Run one command** — Docker handles the rest!

[Detailed instructions below ↓](#option-b-docker-setup-easy-powerful)

---

## 📦 Installation Options

## Option A: Local Setup (Private & Free)

### Step 1: Get the Code
```bash
git clone https://github.com/yourusername/Sentiment-Trading-Alpha.git
cd Sentiment-Trading-Alpha
```

### Step 2: Install Ollama (The AI Brain)
Ollama runs AI on your computer — your data stays private.

1. Download from [ollama.com](https://ollama.com)
2. Install and open it
3. Open your terminal/command prompt and type:
```bash
ollama pull qwen3.5:9b
```

### Step 3: Start the System
**Windows (PowerShell):**
```powershell
# Terminal 1 - Start Ollama
ollama serve

# Terminal 2 - Start the app
pip install -r requirements.txt
python -m playwright install chromium
npm run start
```

**Mac:**
```bash
# Terminal 1 - Start Ollama
ollama serve

# Terminal 2 - Start the app
pip install -r requirements.txt
python -m playwright install chromium
npm run start
```

### Step 4: Open Your Browser
Go to [http://localhost:3000](http://localhost:3000)

🎉 **You're done!** The system starts analyzing news automatically.

---

## Option B: Docker Setup (Easy & Powerful)

### Step 1: Install Docker
- **Windows/Mac:** Download [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- **Linux:** Install Docker and Docker Compose

### Step 2: Get an AI API Key
You'll need an API key from one of these providers:
- **OpenAI** (GPT-4o, GPT-4o-mini) — [platform.openai.com](https://platform.openai.com)
- **OpenRouter** (access to 200+ models) — [openrouter.ai](https://openrouter.ai)
- **Anthropic** (Claude) — [console.anthropic.com](https://console.anthropic.com)

💡 **Tip:** OpenRouter has many free models to try!

### Step 3: Configure & Start
```bash
# 1. Get the code
git clone https://github.com/yourusername/Sentiment-Trading-Alpha.git
cd Sentiment-Trading-Alpha

# 2. Create your config file
cp .env.example .env

# 3. Edit .env with your API key (use any text editor)
# Add your INFERENCE_BACKEND, OPENAI_API_KEY, etc.

# 4. Start everything
docker compose up --build
```

> Day to day: `docker compose up -d` starts the app; stop with `docker compose down` (data persists in the `trading-data` volume). The optional Tailscale `sta` node is **not** included by default; use `docker compose --profile tailscale up -d` to start both (see [Remote access](#remote-access-tailscale)).

### Step 4: Open Your Browser
- **App:** [http://localhost:3000](http://localhost:3000)
- **Settings:** Click "Admin" in the app to configure everything

#### Remote access (Tailscale)
By default Docker only listens on `127.0.0.1`, so the app is reachable from the machine running it. The app adds its admin token to every request itself, so anyone who can open the dashboard has full admin access. Only expose it on a network you trust. To use it from other devices on your tailnet, pick one:
- **`tailscale serve` (recommended):** run `tailscale serve --bg 3000` on the Docker host. No config changes, and you get HTTPS on your `*.ts.net` name.
- **Dedicated `sta` node (Docker sidecar):** `docker compose --profile tailscale up -d` adds a Tailscale container named `sta` that forwards port 80 to the dashboard, so it's reachable at `http://sta` from any device on your tailnet (traffic is WireGuard-encrypted). No auth key: on first start run `docker compose --profile tailscale logs ts`, open the login URL and approve it **within 60 seconds** (the container restarts with a fresh URL after that), or log in once without a timeout:
  ```
  docker compose --profile tailscale stop ts
  docker run -d --name sta-login -v <project>_ts-state:/var/lib/tailscale --entrypoint sh tailscale/tailscale:stable -c "tailscaled --statedir=/var/lib/tailscale --tun=userspace-networking --socket=/tmp/ts.sock >/dev/null 2>&1 & sleep 4; tailscale --socket=/tmp/ts.sock up --hostname=sta --accept-dns=false; sleep 3"
  docker logs sta-login   # open the URL, approve, then: docker rm -f sta-login
  docker compose --profile tailscale up -d
  ```
  Everyone on your tailnet who can reach `sta` gets full admin, so restrict it with Tailscale ACLs.
- **Bind to your Tailscale IP:** set `BIND_ADDR=100.x.y.z` in `.env` and run `docker compose up -d`. Don't use `0.0.0.0` unless you've added your own authentication.

---

## 🖥️ What You'll See

### Unified Navigation
All pages now share a consistent, persistent top-bar navigation shell. The global nav includes:
- **Dashboard** — Main sentiment analysis and signal generation
- **Trade List** — Manage trading opportunities and add symbols to tracking
- **Trading** — Paper trading simulator and Alpaca live trading
- **Alpha Analytics** — Performance metrics, IC, attribution, perturbation testing
- **News & Filings** — Browse RSS articles, Truth Social posts, and SEC EDGAR filings
- **System Health** — Live runtime, model, and data-pull status
- **Admin** — Configuration UI for all system settings
- **About** — Builder notes and project disclaimer

No more hunting for pages or encountering orphaned routes — everything is discoverable from any page.

### Dashboard
- **Needs attention** — one list of everything that wants a human: a tripped live circuit breaker, live dispatch errors (last 7 days), orphaned broker orders, live orders that failed in the last 24h, and Trade List items awaiting review. Each row links to where you fix it.
- **Live News Feed** — See what the AI is reading in real-time
- **Trade Signals** — Clear BUY/SELL/HOLD recommendations
- **Confidence Levels** — HIGH, MEDIUM, or LOW confidence
- **Price Charts** — Visualize the ETFs being analyzed

### Analysis Page
- **Why did the AI say that?** — See the reasoning behind every signal
- **News Sources** — Which articles influenced the decision
- **Risk Metrics** — Understand the downside

### Trading Page
- **One LIVE | PAPER switch** — Live shows only your live Alpaca account (equity, positions, orders, history). Paper has a sub-choice between your Alpaca paper account and the internal strategy ledger. Nothing from the other side is mixed in.
- **Equity chart with range** — 7D, 30D (default), 1Y or Max, with the open positions table directly underneath.
- **Held shares badge** — a position marked **HELD** has shares reserved by open orders (usually a stop-loss or bracket leg). Closing it cancels those orders first, then sells.
- **Close / Close all** — each row has **Close**. **Close all positions** (Live) cancels every open order and sells everything, behind a typed `CLOSE ALL` confirmation that is also enforced by the API.
- **Closed trades and realized P&L** — Live matches your Alpaca fills per stock, oldest buy first, across the full history. One closing order counts as one trade. Stock splits are not adjusted for.
- **Orders tab** — newest first, with the date and time (your local time zone) in the first column. Manual closes, including failures with Alpaca's exact reason, are logged here.

### Paper Trading Simulator
- **Fake money, real testing** — See how strategies would perform
- **No risk** — Learn without losing money
- **Track performance** — See if the AI's suggestions are working

### Market Hours (23/5)
Alpaca trades Sunday 8 PM ET to Friday 8 PM ET: overnight 8 PM–4 AM, pre-market 4–9:30 AM, regular 9:30 AM–4 PM, after-hours 4–8 PM. With **Allow extended hours trading** off (Admin → Live Trading & Safety Limits) the app only trades 9:30 AM–4:00 PM ET; with it on, pre-market, after-hours and overnight are tradeable and overnight orders go out as limit orders. Market holidays are not modelled yet. Details in [REFERENCE.md](REFERENCE.md#market-sessions-alpaca-235).
---

## 📊 Alpha Analytics (/alpha)

The **Alpha Analytics** page is your deep-dive dashboard for understanding system performance and signal quality. Access it at [http://localhost:3000/alpha](http://localhost:3000/alpha) after starting the app.

### What You'll Find:

#### Performance Metrics
- **Win Rate** — Percentage of profitable signals
- **Average Return** — Mean return per trade signal
- **Sharpe Ratio** — Risk-adjusted return metric
- **Maximum Drawdown** — Largest peak-to-trough decline

#### Signal Quality Analysis
- **Confidence vs. Outcome** — See if high-confidence signals actually perform better
- **Asset Performance** — Which ETFs/stocks have the best signal accuracy
- **Time-based Patterns** — Performance by hour, day, or market session

#### Backtesting Insights
- **Historical Accuracy** — How past signals would have performed
- **Regime Analysis** — Performance in bull vs. bear markets
- **False Positive/Negative Rates** — Understand where the AI struggles

#### Why It Matters:
- ✅ **Validate the AI** — Ensure signals are actually predictive, not random
- ✅ **Improve Strategies** — Identify which assets or timeframes work best
- ✅ **Build Confidence** — See data-backed evidence of system performance
- ✅ **Optimize Settings** — Use metrics to fine-tune configuration

> 💡 **Pro Tip:** Check Alpha Analytics regularly to ensure the system maintains high signal quality over time. If win rates drop, it may be time to retrain or adjust news sources.

---

## 🔍 Automatic Opportunity Discovery (NEW!)

Sentiment Trading Alpha now **automatically discovers trading opportunities** from your news articles and SEC filings — no manual ticker input required!

### How It Works:
1. **Scans News Articles** — Reads your news database automatically
2. **Extracts Tickers** — Identifies stock symbols using advanced pattern matching (221+ tickers discovered in testing)
3. **Fetches SEC Insider Data** — Finds recent insider purchases (C-suite/Director buys ≥ $50K)
4. **Scores Opportunities** — Rates each opportunity 0-100 based on catalyst strength
5. **Filters Scams** — 11-flag pump-and-dump detection system
6. **Ranks & Presents** — Shows you the best opportunities first

### Discovery Features:
- **Automatic Ticker Extraction** — No need to manually specify symbols
- **Insider Trading Signals** — Real SEC insider purchase data
- **AI-Powered Scoring** — Ollama integration for intelligent scoring
- **Risk Detection** — Automatic pump-and-dump filtering
- **Fast Performance** — Full pipeline runs in 0.2 seconds

### How to Use:
1. Open the **Trade List** page at [http://localhost:3000/trade-list](http://localhost:3000/trade-list)
2. Click **Discover new** to scan your news database (use **Scan options** to set the minimum score and max results). Qualifying opportunities are added automatically and a "Last scan" summary shows articles processed, tickers discovered and opportunities found.
3. Select any row to see its score, rationale, risk flags and sources
4. Re-analyze, start trading, mark closed or remove from the drawer. Items not touched for 7 days (`data_retention.trade_list_days`) expire from the watchlist.

---

## 📝 Trade List & "Start Trading" Feature

The **Trade List** lets you save interesting symbols and — most importantly — **adds them to active tracking** when you're ready to trade.

### How "Start Trading" Works:
When you click "Start Trading" on any symbol in your Trade List:
1. ✅ **Adds the symbol to tracked symbols** — The analysis pipeline will now include it automatically
2. ✅ **Downloads price history** — Gets historical data for backtesting
3. ✅ **Resolves the company and generates match terms** — Looks up the company name and a one-line business description, then builds identity terms (name, products) and context terms (industry language) for matching news. See [How news is matched to a symbol](#how-news-is-matched-to-a-symbol)
4. ✅ **Updates your list** — Moves the opportunity to "trading" status
5. ✅ **Runs the trading engine immediately** — A background analysis of your full tracked set (trigger `start_trading`) produces the new symbol's first signal right away, instead of waiting for the next scheduled run. If another analysis is already running it is skipped and the symbol is picked up on the next run.

**The result:** The symbol is analyzed by the trading engine as soon as you click Start Trading.

### How news is matched to a symbol
Stage 1 decides which articles are about which symbol before any AI reasoning happens:
- **Identity match** — the article names the company, one of its products, or the ticker in an unambiguous form (`$NOW`, `(NYSE:NET)`, `NASDAQ: NET`). Only identity matches count as **DIRECT** exposure.
- **Context match** — only industry, supplier or macro language matched. These are **INDIRECT** at most and never DIRECT.
- **No match** — the article is ignored for that symbol and the AI may answer `UNRELATED`.
- **Ticker words** — tickers that are ordinary words (`NOW`, `NET`) never match the plain word ("for now", "net income"); they need the company name or a ticker form. Ticker forms are checked against the original-case text.
- **Company name needed** — set it under Admin → Symbols & Feeds (company alias) or let it resolve automatically. If none resolves, the log says so and the symbol uses strict ticker matching only; the AI is never asked to guess what a ticker is.
- **Your own terms** — terms you edit in the Admin UI are marked manual and are not overwritten by the 30-day regeneration.
- **See it working** — run with `VERBOSE=1` to print each match's type and matched terms.

### What the Trade List score means:
The 0–100 score is an **evidence rating**, then **gated by the analysis verdict**:
- Evidence older than `trade_list_scoring.evidence_max_age_days` (news 7d, insider buys 30d, filings 14d) no longer counts as corroboration or catalyst, and fresh news carries its real age.
- After an analysis, the rating is capped/scaled by what the analysis concluded: `UNRELATED` exposure caps at 20, a `HOLD` verdict caps at 40, and confidence under 35% halves it. A card can no longer sit at 70 while its rationale says "no catalyst".
- All values live in `logic_config.json` → `trade_list_scoring`. Run with `VERBOSE=1` to see the evidence score, the gate applied and why.

### Trade List Features:
- **Save Opportunities** — Keep track of symbols you want to monitor
- **Start Trading** — Add symbols to active tracking with one click
- **Organize by Status** — Filter by watchlist, active trades, or closed trades
- **Track Performance** — Monitor your saved opportunities over time
- **Quick Actions** — Update status, remove from list
- **Summary Statistics** — View total opportunities, average scores, and more

### How to Use:
1. Add symbols to your Trade List from anywhere in the app
2. Visit the **Trade List page** at [http://localhost:3000/trade-list](http://localhost:3000/trade-list)
3. Click "Start Trading" on any symbol you want to actively track
4. The symbol is now added to your tracked list and will be analyzed automatically
5. Verify it's being tracked by checking the Admin panel ("Symbols + RSS")

---

## ⚙️ Configuration (Made Simple)

Everything is configured through a friendly **Admin Web Interface** — no coding required!

### What You Can Customize:
- **Which stocks/ETFs to analyze** — SPY, QQQ, USO, Bitcoin funds, or add your own
- **How often to check news** — Every 30 minutes? Every hour?
- **Risk level** — Conservative, moderate, or aggressive
- **News sources** — Choose which RSS feeds to monitor (Google News removed due to 503 errors)
- **AI settings** — Switch between local and cloud AI, pick different models

### 📰 News Sources (Updated)

**⚠️ Google News Removed**: Google News RSS feeds were consistently returning 503 errors, so all Google News sources have been disabled. The system now uses only direct RSS feeds from publisher websites.

**Current Enabled Sources** (10 total):
- **Markets**: CNBC, Yahoo Finance, Seeking Alpha, MarketWatch, Investing.com
- **Crypto**: CoinDesk, Cointelegraph, Bitcoin Magazine  
- **Central Banks**: Federal Reserve, SEC
- **Note**: Reuters, Bloomberg, ECB, and others are disabled due to lack of free RSS feeds

**Optional Sources** (require API credentials):
- **Reddit**: 17 subreddits for stock mentions (requires Reddit API credentials)

### How the Admin page is organised
Settings are grouped by what you are trying to do:
- **Setup** — Models & Providers; Symbols & Feeds
- **Strategy** — Risk Profile & Pipeline; Entry, Exit & Sizing Rules
- **Safety & Live** — Live Trading & Safety Limits (arming Live, order and loss limits, session guardrails)
- **Automation & Alerts** — Auto-run, Snapshots & Telegram

Use the **Find a setting** box (for example "stop loss" or "telegram") to jump to the right section. Sections marked **LIVE** can change real-money behaviour. An amber dot with a number shows how many unsaved changes a section has. Changes stay on the page until you press **Save changes**; saving a live-affecting change while Live is armed asks you to type `LIVE`.

### How to Access Admin:
1. Start the app
2. Click the "Admin" link in the top navigation
3. (Optional) Set a password for security

---

## 💡 Understanding the Signals

### What the AI Analyzes:
| Factor | Example |
|--------|---------|
| **Geopolitical Events** | "Trade war tensions rise" → Bearish for stocks |
| **Economic Data** | "Fed raises interest rates" → Bearish for growth stocks |
| **Oil Supply** | "OPEC cuts production" → Bullish for oil (USO) |
| **Crypto News** | "Bitcoin ETF approved" → Bullish for Bitcoin funds |

### Signal Strength:
- **HIGH confidence** (75%+) — Strong evidence, clear direction
- **MEDIUM confidence** (50-75%) — Good evidence, some uncertainty
- **LOW confidence** (<50%) — Mixed signals, proceed with caution

### Leverage Explained:
The system may suggest leveraged ETFs (2x or 3x) for high-confidence trades:
- **2x ETF** (like QLD) = Moves 2x the underlying stock
- **3x ETF** (like TQQQ) = Moves 3x the underlying stock
- ⚠️ **Warning:** Leverage amplifies both gains AND losses!

---

## 🛡️ Safety & Risk Management

### Built-in Safety Features:
- ✅ **Paper trading first** — Test everything with fake money
- ✅ **Confidence thresholds** — Won't trade on weak signals
- ✅ **Stop-loss suggestions** — Helps limit potential losses
- ✅ **Position sizing** — Recommends appropriate trade sizes
- ✅ **Audit trail** — Every decision is logged and explainable

### Your Responsibilities:
- 🔒 **Never risk money you can't afford to lose**
- 🔒 **Understand every trade before considering it**
- 🔒 **Test thoroughly with paper trading first**
- 🔒 **Remember: past performance ≠ future results**

---

## ❓ Frequently Asked Questions

### "Is this legal?"
Yes! It's a research and analysis tool. Just don't use it for insider trading or market manipulation.

### "Do I need to know how to code?"
No! The Docker setup requires zero coding. The local setup needs basic terminal/command prompt usage.

### "Is my data safe?"
- **Local setup:** Everything stays on your computer
- **Cloud setup:** API keys are encrypted; news data is stored locally

### "How much does it cost?"
- **Local setup:** Free (uses your computer's processing power)
- **Cloud setup:** Depends on your AI provider (typically $5-20/month for casual use)

### "Can I use this with real money?"
Technically yes (via Alpaca integration), but we strongly recommend:
1. Extensive paper trading first
2. Understanding every aspect of the system
3. Starting with very small amounts
4. Never risking money you can't afford to lose

### "What if something breaks?"
- Check the [Troubleshooting](#troubleshooting) section
- Enable "Verbose Mode" to see detailed logs
- Open an issue on GitHub

---

## 🔧 Troubleshooting

### "The app won't start"
- **Check:** Is Ollama running? (Local setup)
- **Check:** Is Docker running? (Docker setup)
- **Check:** Are ports 3000 and 8000 free?

### "No signals appearing"
- **Wait:** The system needs 5-10 minutes to analyze the first batch of news
- **Check:** Is the AI configured correctly? (Admin → LLM Configuration)
- **Check:** Are news sources enabled? (Admin → RSS Sources)

### "AI isn't working"
- **Local:** Run `ollama list` to see if a model is installed
- **Cloud:** Verify your API key in Admin settings
- **Test:** Use the "Test Connection" button in Admin

### Enable Debug Mode
If you need more details:

**Backend (Windows):**
```powershell
python run.py --verbose
```

**Backend (Mac):**
```bash
python3.12 run.py --verbose
```

**Frontend:**
```bash
cd frontend
npm run dev:verbose
```

---

## 📚 Learn More

### For Curious Minds:
- **[How It Works](REFERENCE.md)** — Technical details about the AI pipeline
- **[Alpha Analytics](http://localhost:3000/alpha)** — Deep dive into performance metrics
- **[Configuration Guide](REFERENCE.md#configuration)** — All the settings explained

### For Developers:
- The codebase is open-source and well-documented
- Python backend (FastAPI) + React frontend (Next.js)
- Contributions welcome!

---

## ⚖️ Legal Stuff

**License:** Apache 2.0 (open-source)

**Disclaimer:** This software is for educational and research purposes only. It is NOT financial advice. The creators are not financial advisors. Trading involves substantial risk of loss. Past performance does not guarantee future results. Consult a qualified financial advisor before making investment decisions.

**No Liability:** The creators of this software are not responsible for any financial losses incurred from using this tool.

---

## 🙏 Attribution

This project incorporates components from **[SignalScope](https://github.com/aleibovici/signalscope)** (MIT License) for automatic ticker discovery and signal aggregation.

**Copyright (c) 2026 SignalScope contributors**

The following modules were ported from SignalScope:
- `backend/services/data_ingestion/ticker_extractor.py` - Automatic ticker extraction from text
- `backend/services/data_ingestion/reddit_client.py` - Reddit signal source
- `backend/services/data_ingestion/sec_insider_client.py` - SEC insider trading data
- `backend/services/analysis/signal_aggregator.py` - Signal aggregation by ticker
- `backend/services/risk/pump_dump_detector.py` - Pump-and-dump detection
- `backend/services/scoring/advanced_scorer.py` - Advanced scoring system
- `backend/services/scoring/ollama_client.py` - Ollama integration

SignalScope's automatic ticker discovery system enables this project to find trading opportunities without manual ticker input. Thank you to the SignalScope contributors!

---

## 🙏 Support & Community

- **Bug Reports:** [Open an issue on GitHub](https://github.com/techjeffe/Sentiment-Trading-Alpha/issues)
- **Feature Requests:** We'd love to hear your ideas!
- **Questions:** Check the FAQ above or open a discussion

---


*Remember: The best traders never stop learning. Use this tool to learn, test, and understand — not to get rich quick.*
