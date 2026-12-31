# Release Notes

## 🧮 Live realized P&L and closed trades are correct again (#146)

- Closed trades could pair a buy of one stock with a sell of another, or a sell with a later buy, and the live summary only read the newest 100 fills. Buys and sells are now matched per stock in time order over the full fill history.
- One closing order is now one trade, so win rate and trade counts differ from before.
- A paper-trading reset now detaches old Alpaca orders. Before, reused ids linked them to new paper trades, which also affected the size of live closing orders.
- **Upgrade note:** on first start a migration moves stale links to `alpaca_orders.legacy_paper_trade_id`. Back up your database first.
- The non-working "Show More Older Trades" button on the live view is gone; the table already lists every closed trade.

## 🛟 Fallback models manage positions but don't open them (#142)

**Why.** Local models keep your analysis private and cheap, but the machine running them isn't always free: it may be gaming, asleep or away. An OpenAI-compatible router can fail over to another machine or a hosted model so analysis keeps running. Until now STA couldn't tell, so a fallback model's signal could open a position just like your tested one.

- STA reads the router's `X-LLM-Backend` / `X-LLM-Model` headers and records, per run, which backend and model answered.
- List your trusted backends in `llm_fallback.primary_backends` or `LLM_PRIMARY_BACKENDS`. A run that used any other backend opens and adds to nothing; it still closes and manages existing positions.
- Off by default, so nothing changes without a router that sends those headers. See "LLM Routers and Fallback Models" in REFERENCE.md.

## 🧩 New symbols get their terms generated on oMLX / OpenAI-compatible backends (#139)

- Adding a symbol in Admin queues background term generation, but with the `omlx` or `openai` backend it called api.openai.com instead of your configured endpoint ("not a valid model ID"), so the symbol stayed at "no relevant articles". Term generation now uses the saved base URL, provider and backend.
- The red-team review step had the same defect and failed (non-fatally) on every run; it now uses the configured endpoint too.
- Placeholder terms (such as `...`) are rejected and never stored; a symbol whose stored terms are only placeholders is treated as having none and regenerates.

## 🌐 Tailscale addresses accepted for local LLM servers (#137)

- `http://` base URLs for OpenAI-compatible, omlx and vLLM servers are only allowed on private networks, and the check did not recognise Tailscale (CGNAT `100.64.0.0/10`) addresses. Saving something like `http://100.106.251.76:11434/v1` was silently ignored. Those addresses now count as private; public `http://` addresses are still rejected.

## ⏱️ Auto-run no longer re-runs every minute (#135)

- The auto-run scheduler never recorded its own start and completion, so after the last recorded run was older than `auto_run_interval_minutes` it ran again on every 60 s loop (observed: a 15 min interval, next run one minute after the previous finished). With paper or live execution on, that would have meant an order attempt per minute during market hours.
- It now records each run (success or failure), so runs, including failed ones, are spaced by the configured interval. Verified live: consecutive runs 15 min apart.

## 🖥️ Local llama.cpp servers now work with the vLLM backend (#131, #133)

- **Valid JSON from llama.cpp (#131):** the `vllm` backend now also sends `json_schema`. llama.cpp's `llama-server` ignores `guided_json` and `response_format` and answered in prose, so every analysis failed with "Model did not return valid JSON". Real vLLM ignores the extra field.
- **One request at a time to local servers (#133):** `vllm` and `omlx` now obey `ollama_parallel_slots` (default 1), like Ollama. Previously the app fired all Stage 1/2 calls at once at a single-slot server and the later ones hit the 180 s client timeout. Only the cloud `openai` backend stays unlimited. If you run a vLLM server that batches requests, raise `ollama_parallel_slots` in Admin.
- Operational note: with a slow local model a full run needs more than the old `ANALYSIS_MAX_SECONDS=300` in `.env`; the example value is unchanged, set it to what your hardware needs.

## 🧪 News risk filters tested: none helps (#121)

- New developer script `backend/scripts/risk_filter_eval.py` tests five pre-registered filters (bearish lean, high bluster, earnings event, policy event, no matched news) against random filters on the long-everything baseline, for both Plutus and Qwen runs.
- Result on the Jun-Sep 2026 development data: no filter beats random in both models and both halves. Nothing in live trading changes.

## 🎯 Entity linking: stricter DIRECT, generic phrases demoted (#124, #128)

- **DIRECT now needs the company in the title or summary** (#124), and titles that are market wraps, mover lists or multi-company headlines are demoted to INDIRECT. On the 200 human-labelled pairs DIRECT precision went from 62% to 94% (in-sample: the rules were designed on that sample, so expect less on new data; DIRECT volume is lower). Configurable under `entity_linking.direct_demotion`.
- **Generic identity phrases are demoted** (#128): a model-proposed identity term with no company-name token (for example "memory chips" for Micron) must co-occur with the company in at least half of the archive articles that contain it, otherwise it becomes a context term. Configurable under `entity_linking.identity_validation`.

## 🛠️ Docker builds from a Windows checkout (#125)

- `.gitattributes` forces LF line endings on `*.sh`, so `start.sh` no longer breaks the container on Windows clones.

## 📰 Opinion and "theory" articles are now ignored (#122)

- Evergreen pieces such as price predictions, "Is X a buy?", "Should you buy...", "X vs. Y: which is the better buy", "History says..." and "N stocks to buy" are dropped by title before entity matching and analysis. They name a company but carry no event.
- Patterns are editable in `logic_config.json` under `article_filters.exclude_commentary` (`enabled`, `title_patterns`). Excluded counts and patterns appear in the analysis trace and with `VERBOSE=1`.
- About 5% of archived articles are excluded. On the 200 human-labelled pairs the filter removed 12 not-relevant and 2 indirectly-relevant pairs and none that were directly about the company.

## 🔬 Archive replay is now valid, with placebos; the sentiment signal shows no edge (#117 Part B)

- **Replay fixes:** real article discovery times (no look-ahead), no pricing before a symbol lists, one chronological position ledger across decision times (restored on resume), flips no longer double-count, stops fill at a gap open, the entry bar's high/low count, 1d/3d/1w use trading sessions, and `n_posts` is recorded.
- **Report:** benchmark-adjusted returns, cross-sectional rank IC, Newey-West and day-clustered t-statistics, base rates beside hit rates, costs at 1x/2x (default 0, commission-free), and placebos (long everything, random entry, shuffled scores). `--apply` refuses to change thresholds while a placebo fails. New `resimulate` re-prices an old seed DB without the model; `--policy lean` trades every lean for analysis.
- **Result on development data (Jun-Sep 2026, not out-of-sample):** with the fixes and correct entity linking, neither Plutus nor Qwen shows a direction signal. Trading every call averages -0.21% (Plutus) and -0.16% (Qwen) per trade at zero cost, no better than buying everything (-0.19%), and beats only 14% of random entries. **Do not trade real money on this signal;** forward paper trading is the next test.
- **Entity-linking human labels (200 pairs):** DIRECT precision 62% (24% counting only articles directly about the company), below the 90% target. Remaining false positives are mostly market wraps and stock lists that mention a company in passing. Tracked in a follow-up issue.

## 🧪 Archive seed script and optional soft-directional scoring, both inert by default (#116)

- Adds `backend/scripts/seed_from_archive.py` (developer tool; replays the stored news archive on local Ollama, live DB opened read-only) and `sentiment_scoring.soft_directional` (default **off**: a HOLD keeps its signed lean so the per-symbol entry gate decides). No live behaviour changes.
- **Do not apply seeded thresholds yet.** The replay's measured results (profit factor 0.47) came from a replay with look-ahead and pricing defects; the fixes are #117 Part B.
- Fixed `.gitignore` (a broken line stopped `CLAUDE.md` being ignored).

## 🔗 Entity linking overhaul: news is matched to companies, not guessed keywords (#117 Part A)

- **Bug fixed:** stored proxy terms described the wrong companies (AMR got airline and chip terms, NOW and NET matched the words "now" and "net income", SGI and MKC got AI-chip terms). Keyword generation only saw the ticker, so the model guessed.
- **Company first:** the company name and a one-line description are resolved (your Admin company alias, then a cached lookup) before any terms are generated. If none resolves, the symbol uses strict ticker matching and the model is never asked to guess.
- **Identity vs context:** identity terms (name, brands, ticker forms like `$NOW` / `(NYSE:NET)`) are separated from context terms (industry language). Only a prominent identity match (title/summary, or 2+ mentions) is **DIRECT**; context-only is **INDIRECT** at most. Ambiguous tickers (NOW, NET, META...) need the company name or a ticker form, checked on the original-case text.
- **Exposure hint** now comes from match type, not share of matched articles. The Stage 2 "attribute even if not named" rule and the semiconductor example terms are gone; `UNRELATED` is an expected answer. `VERBOSE=1` prints each match's type and terms.
- **Migration (run `migrate.py`):** adds `symbol_proxy_terms_meta`, backs up and clears previously generated terms once (kept under `legacy_terms`) so they regenerate with company context; terms without a generation timestamp are treated as yours and kept. Terms you edit in Admin are marked manual and survive regeneration.
- **QQQ static terms:** dropped `antitrust`, `data privacy` and the rate terms. **`entry_thresholds.by_symbol_auto` is now disabled**, because it tuned thresholds on trades made from the wrong mappings.
- **Known limit:** on a 200-pair sample labelled by Claude (not a human), DIRECT precision is about 62% and recall about 82% (target was 90% / 80%). Remaining misses are mostly market wraps and mover lists that name a company repeatedly. Past backtests and `/alpha` data used the old mappings. Part B (replay correctness and placebos) is still open.

## 🎯 Per-symbol entry thresholds, short-side gate, and auto-calibration (#114)

- **Per-symbol entry thresholds** (`entry_thresholds.by_symbol` in `logic_config.json`): chronic negative-edge symbols now need a stronger score before a NEW entry — seeded from realized P&L: SPCX/AVGO/NET 0.50, ORCL/NVDA/QQQ 0.45 (global gate stays 0.42). Regime-adaptation volatility scaling still applies on top.
- **Asymmetric short gate** (`entry_thresholds.short_multiplier = 1.1`): SHORT entries must clear 0.462 instead of 0.42 — shorts were net-negative in paper trading and flagged in 6 of 9 weekly feedback reports.
- **Weekly auto-calibration** (`entry_thresholds.by_symbol_auto`): the Friday 4pm CT feedback job now recomputes `by_symbol` from trailing 90-day closed paper trades — negative-edge symbols (≥20 trades, PF < 1) step up by 0.05 (cap 0.65), strong symbols (PF ≥ 1.25) step back toward the global gate, middle band keeps the current value. Takes effect in a running server without restart and persists across rebuilds. Merge-preserving: symbols with no fresh evidence keep their seeds.
- **SHORT score blend fixed**: the sentiment-service SHORT fallback now uses the engine's documented 40% bluster / 60% policy blend instead of `max(|bluster|, policy)`.
## 🕒 Fix: Orders tab times were shifted by the UTC offset (#91)

- The backend sends UTC timestamps with no zone suffix, which the browser read as local time (an order placed Fri 8:53 PM CST showed as Sat 2:53 AM). Order times are now interpreted as UTC and shown in your local time zone.
## 🔌 Local "Test Connection" tests Local (#111)

- **Bug fixed:** with Local selected (not yet saved) and a cloud backend saved, Test Connection reported OpenRouter's catalog ("439 models, active: aion-labs/aion-2.0"). It now tests the backend implied by the selected local provider (Ollama, or vLLM for the others) via a validated `backend` query param on `/ollama/status`. It uses the **saved** URL for that backend (no URL is accepted on this unauthenticated route), so save URL edits before testing.
## 🧭 Model pickers moved to Models & Providers; local models always listed (#109)

- **Admin → Setup → Models & Providers** now contains everything about models: provider/key/URL (LLM Configuration), then **Analysis depth** and the **Stage 1 / Stage 2 model pickers** (Model Orchestration). They used to be under *Strategy → Risk Profile & Pipeline*, which is why there was nowhere obvious to set a model. *Risk Profile & Pipeline* keeps risk profile, red-team review, article volume and parallel slots. Admin search keywords and the per-section "unsaved" dot follow the move.
- **Bug fixed:** "No Ollama models detected" with Ollama running. Local models were only fetched when the *saved* backend was Ollama; with a cloud backend saved the list was always empty. Ollama is now always queried (cloud models were already independent), so the pickers show both while you switch between Local and Cloud. The empty-state message is now backend-aware instead of always saying Ollama.
## 🔧 `.env` no longer overwrites model / URL settings saved in Admin (#107)

- **Bug fixed:** `OPENAI_MODEL`, `OPENAI_BASE_URL`, `OLLAMA_URL` and `INFERENCE_BACKEND` from `.env` were re-applied on **every config read**, so a model, cloud URL or Ollama URL saved in Admin reverted immediately (it looked like the model could not be changed).
- Environment variables now only **seed** a setting while it is blank or still at its shipped default (`gpt-4o-mini`, `https://api.openai.com/v1`, `http://localhost:11434/api/generate`, backend `ollama`). Anything you choose in Admin wins and survives restarts and rebuilds. To go back to the `.env` value, set the field back to its default.
- Existing installs: your saved values are unchanged (the current `.env` values were already saved), you can now edit them.
## 🧯 Status checks no longer bill a random OpenRouter model (aion-labs/aion-2.0) (#105)

- **Bug fixed:** the cloud status/Test Connection check verified your key by sending a real 1-token chat request to the *alphabetically first* model in the provider's catalog. On OpenRouter that is `aion-labs/aion-2.0`, so it showed up on your key even though the app never uses it. It also reported that model as the "active" one.
- The probe now targets only your **configured model** (`openai_model`, or `OPENAI_MODEL`), is **skipped** if none is set, and its result is **cached** (10 min on success, 1 min on failure) so UI polling costs nothing. `active_model` now reports the configured model. Local-backend model listings no longer make chat calls at all (list only).
## 🔇 yfinance `Ticker.fast_info` DeprecationWarning removed (#103)

- `get_realtime_quote` no longer uses the deprecated `Ticker.fast_info` (which logged a warning on every quote with yfinance 1.9). Last price, previous close and day range now come from daily history bars (same values: most recent regular session, previous close = the session before). The extended-hours 1-minute path is unchanged. The quote's `source` label is now `yfinance_daily_history` (was `yfinance_fast_info`); nothing in the codebase reads it.
## 🏷 OpenRouter now sees which app is using the tokens (#101)

- Requests to `openrouter.ai` (chat completions, model list, status check) now send `X-Title: Sentiment Trading Alpha` and `HTTP-Referer` (the project's GitHub URL), so usage is attributed to the app in your OpenRouter dashboard. Other providers (OpenAI, custom, local) do not receive these headers. No config or migration needed.

## 🎯 Trade List score now respects evidence age and the analysis verdict; Start Trading runs the engine (#99)

- **Bug fixed:** INBX scored 70 with a Neutral/HOLD "stale, already priced" rationale, and TSN scored 70 with `UNRELATED` exposure, 5% confidence and HOLD. The rating counted evidence volume only: news was scored as a fixed 24h old whatever its age, and the analysis verdict never reached the score.
- **Evidence age:** news/insider/filing evidence older than `trade_list_scoring.evidence_max_age_days` (7/30/14 days) no longer counts as corroboration or catalyst; fresh news carries its real age. All-stale evidence rates `all_stale_score` (15).
- **Analysis gate:** after an analysis the rating is capped by `UNRELATED` (20) or `HOLD` (40) and halved below 35% confidence. All thresholds are in `logic_config.json` → `trade_list_scoring`; `VERBOSE=1` prints the evidence score, gate and reasons. Existing stored scores update the next time an item is analyzed.
- `SentimentScore` gains an optional `exposure_type` (additive, no migration).
- **Start Trading** now queues an immediate background engine run over the tracked set (`trigger_source=start_trading`) instead of waiting for the next scheduled run.
- Tests: stale-evidence, gate (INBX/TSN cases) and Start Trading engine hand-off. README and REFERENCE updated.

## 🎨 UI/UX pass: Admin by task, one Live|Paper switch, Close all, held-shares badge, Needs attention (#97)

- **Admin** is regrouped by task: Setup (Models & Providers, Symbols & Feeds) · Strategy (Risk Profile & Pipeline, Entry/Exit & Sizing Rules) · Safety & Live (Live Trading & Safety Limits) · Automation & Alerts. New **Find a setting** search (matches field names, e.g. "stop loss", "telegram"), **LIVE** badges on sections that can change real-money behaviour, and an amber **unsaved-changes count per section**. Section ids and Save/Discard/typed-`LIVE` behaviour are unchanged.
- **Trading**: one **LIVE | PAPER** switch (Paper has Alpaca paper / Strategy ledger). A **HELD** badge on positions whose shares are reserved by open orders (`qty_available < qty`), so a Close that needs to release stops is visible beforehand. **Close all positions** on the Live table: cancels open orders and sells everything, behind a typed `CLOSE ALL` dialog; new `POST /alpaca/positions/close-all` enforces mode + the phrase server-side and logs every order.
- **Dashboard** gains **Needs attention**: tripped circuit breaker, live dispatch errors (last 7 days), orphaned orders, live orders that failed in the last 24h, Trade List items awaiting review, each linking to the fix. Older unacknowledged dispatch errors (138 from September) are no longer surfaced.
- README (Trading page, Admin layout, Market Hours) and REFERENCE (close endpoints, 23/5 session table) updated.

## 🎨 Trading page: live shows only live, positions under the chart, equity range picker (#95)

- **Equity range picker** on the broker equity charts: **7D** (minimum), **30D** (default), **1Y**, **Max**. Max/1Y trim the zero-equity padding Alpaca returns before the account was funded; long ranges show the year in the tooltip.
- **Readable chart**: y-axis ticks no longer collapse to "$1.0k / $1.0k" on small accounts, and the chart is taller.
- **Positions directly below the equity chart** on the Live Overview (the Positions tab still has them).
- **Live means live**: the collapsed "Paper Trading — strategy simulation" expander is gone from the Live track; the Broker accounts table, order log, its counts and failure banners are scoped to the selected track (Live → live only; paper tracks → paper only).

## 🌙 Session logic updated for 23/5 trading; extended-hours toggle now honoured (#93)

- New `services/market_hours.py` is the single schedule used by paper trading **and** Alpaca dispatch: overnight 8 PM–4 AM, pre-market 4–9:30, regular 9:30–4, after-hours 4–8 PM; **the week runs Sunday 8 PM ET → Friday 8 PM ET** (Friday night, Saturday and Sunday daytime are closed).
- Previously `market_status` called every weekday hour tradeable regardless of the Admin toggle (and Friday night after 8 PM as "Overnight"), while the broker side ignored overnight entirely, so paper logic and live dispatch saw different markets. Now with **Allow extended hours trading off, only 9:30–4:00 ET is tradeable**; with it on, pre-market, after-hours and the overnight session are, and overnight orders go out as limit orders with `extended_hours` as Alpaca requires.
- Not yet modelled: market holidays (Alpaca skips the overnight session before a full holiday).

## 🛠 Manual Close now releases shares held by open orders (#89)

- Closing a position could fail with Alpaca `403 insufficient qty available … held_for_orders` when an open stop/bracket leg reserved all the shares (seen on SGI). Manual **Close** now handles exactly that error: it cancels the symbol's open orders, waits for the cancels, and retries once. Any other error is reported as before, with nothing cancelled.
- If the retry still fails, the error says how many orders were cancelled and that the position may now be unprotected. The cancelled order IDs are stored on the logged close order. Automatic dispatch is unchanged.

## 🕒 Orders tab: Date / Time column first, newest on top (#87)

- **Date / Time** (weekday, date, time) is now the first column instead of being at the far right of a scrolling table.
- Default sort is **newest first** with the arrow shown on the header, and the header line says "sorted by time, newest first". The sort key falls back to created time, so error/skipped rows without a submit time sort correctly instead of sinking to the bottom.

## 🧭 Discovery page folded into Trade List (#85)

- **Removed `/discovery`** and its nav entry; `/discovery` now redirects to `/trade-list`. Trade List's **Discover new** already ran the same scan and auto-adds results.
- Kept the good parts of Discovery on Trade List: **Scan options** (min score, max results, passed to the scan), a dismissible **Last scan** summary (articles processed, tickers discovered, opportunities found, duration), and plain-language score labels (Strong / Moderate / Weak signal, Noise) in the detail drawer. P&D risk badges already existed there.
- Discovery's manual "Add" also pushed the symbol into Tracked Symbols; that now happens only through **Start trading**, as on the Trade List already.
- README quick start updated.

## 🛠 Fix: Alpha Analytics "Backend unreachable" (#83)

- The Alpha page called `/api/alpha/score-validation`, which had no Next.js proxy route, so every load 404'd and was mislabelled "Backend unreachable". Added the route.
- All `/api/alpha/*` proxies now forward `X-Admin-Token` (new `adminHeaders()` in `lib/backend-api.ts`); previously they'd get 401 from the admin-protected backend.
- The page now shows the real failure (status/detail) and reserves "Backend unreachable" for a genuine 503.

## 🔖 v1.1.0 — Manual close visibility on the Orders tab (#78)

- **Version bumped to 1.1.0** (backend `__version__`, FastAPI app/health, frontend `package.json`, health route and page).
- **Manual live "Close" now appears on Trading → Orders.** The close endpoint previously called Alpaca directly and never wrote to `alpaca_orders`, which is all the Orders tab reads, so a queued or rejected close was invisible. Accepted closes are now logged (and picked up by the fill poller); failures are logged as errors with Alpaca's actual message (e.g. `insufficient qty available … held_for_orders`).
- After a close the UI jumps to the Orders tab with a "close order accepted and pending fill" notice.
- Order times now show **weekday + date + time** (year added when not the current year); Submitted falls back to created time when Alpaca gave none.
## 🧹 Trade List items now expire (#79)

- Watchlist opportunities are hidden once their last activity (`analyzed_at`, else `added_at`) is older than `data_retention.trade_list_days` in `logic_config.json` (default **7**; `0` disables). Re-analyzing an item keeps it alive.
- Expired rows no longer block re-adding the same symbol, are excluded from *Analyze all* (so they can't be silently resurrected) and from the summary counts. Only the watchlist expires; trading/closed rows are untouched. Rows are hidden, not deleted.

## 🎨 UI redesign 5/5: Admin grouped sections, explicit Save, live-change confirmation (#76)

- **Grouped navigation** — Strategy (Risk Profile & Pipeline) · Models (Model & Provider Routing, now its own section) · Execution (Execution Controls, Execution Rules) · Data & System. Each page shows its real title and description instead of a generic "Configuration" header.
- **Explicit Save** — the floating "Back / Save & Exit" panel is gone (and the copy that claimed changes "save instantly" was wrong). A bottom bar appears only with unsaved edits: dirty indicator, number of changed settings, **Discard**, **Save changes**; the header also shows "Unsaved changes". Saved/failed status shows in the same bar. Leaving with unsaved edits still triggers the existing prompt.
- **Live safety** — while Alpaca Live is armed, saving settings that touch real-money execution (risk profile/policy, Alpaca limits, execution rules, tracked symbols, entry/stop/cooldown logic…) requires typing `LIVE` in a modal that names the target account and lists what changes; the bar flags "N affect LIVE execution". Disarming Live (switching to Paper/Off) now requires the same typed confirmation; arming keeps its existing `ACTIVATE ALPACA LIVE TRADING` confirmation. The dirty-leave "Save & leave" path goes through the same gate.

## 🎨 UI redesign 4/5: Trade List table + detail drawer (#74)

- **Sortable, filterable table** replaces prose cards with five inline buttons: score bar, ticker (NEW / P&D RISK flags), company, sources (first two + count), status, confidence, updated. Status tabs, min-score and free-text search (ticker / company / source).
- **Debug strings stripped** — the scorer's `policy=… bluster=… confidence=…` tail is parsed out of the rationale (`app/trade-list/parse.ts`); confidence gets its own column, and the raw numbers only appear in the drawer when debug mode is on.
- **Slide-over drawer** (row click / Enter; Esc or backdrop to close): score / confidence / signal, full rationale, risk flags, sources, and all actions — Re-analyze, Start trading, Mark closed, Remove (inline two-step confirm), View news.
- Blocking `alert()` / `confirm()` dialogs replaced by toasts and the inline confirm. Source-detail modal now layers above the drawer.
- New shared `useDebugMode` (persisted); the Dashboard's *Show debug tab* now uses it, so the setting survives reloads and applies here too.

## 🎨 UI redesign 3/5: Trading — summary strip & Live-vs-Paper safety (#72)

- **One summary strip** replaces the 8 stat tiles and nested broker boxes: Equity, Today's P&L (equity − last close on broker tracks; open P&L on the strategy ledger, labelled as such), Open positions, and **Live execution ARMED / Disarmed / Not configured** (shown on every track). Remaining detail numbers are one quiet text line.
- **Unmistakable Live vs Paper** — Live gets a crimson page header with a heavy top rule and a `LIVE` title badge, a "you are viewing your LIVE account — buttons act on real money" banner, and a crimson strip headed `LIVE · REAL MONEY`. Paper stays cool slate with `PAPER · SIMULATED`. `PageShell` gained `accent` / `badge` props.
- **Broker accounts** are now a compact flat table (Paper and Live rows, Live tinted).
- **Sortable tables** — open positions (strategy + Alpaca live) and the order log sort by any numeric/text column (asc → desc → off, `aria-sort`). New `components/trading/sortable.tsx`.
- Charts remain below the summary/accounts.

## 🎨 UI redesign 2/5: Dashboard first-paint (#68)

- **No dead air** — price strip shows skeleton chips, then last-seen quotes labelled `cached` until live quotes arrive; the signal area shows a skeleton while the last saved run hydrates (previously flashed an empty "Ready" card).
- **Fix: price strip collapsing to one symbol** — the Dashboard fetches prices before config loads (default symbols) and again for tracked symbols; the slow first response could land last and overwrite the good one. Out-of-date responses are now discarded.
- **Last-run strip**: Fresh/Saved badge, age, model (extraction → reasoning), article count, run id and a **SIGNAL FLIP** badge vs. the previous run.
- **Per-symbol cards** show **BUY / SELL / HOLD** with Bluster, Policy and Confidence (previously LONG/SHORT thesis); symbols with no scored articles collapse to one line; scored symbols outside the tracked list are shown too.
- **Analysis History** is a compact, clickable table; selecting a run loads it on the Signal tab (VIEWING / FLIP / GAP badges).
- Idle copy no longer says "local Ollama … No model detected"; includes the Analyze CTA. Dark thin scrollbars.

## 🐛 Fix: Trade List per-ticker analyses were saved as portfolio runs (#69)

- **Bug** — Trade List *Re-analyze* / *Analyze All* run the full pipeline for **one** symbol and stored the result as an ordinary analysis run. The Dashboard then showed that one-ticker run as the latest signal (tracked symbols "No data", history flooded with INBX/TSN/IESC…), the next portfolio run's hysteresis/previous-signal was computed against a one-ticker run, Telegram/remote snapshots and the avg-run-duration estimate used it, and snapshot retention (default 12) let a batch of ticker runs evict every real portfolio run.
- **Fix** — `trigger_source` is now persisted in `run_metadata`; new `database/run_scope.py` (`portfolio_runs` / `ticker_runs`) is applied to the dashboard snapshot list, debug/latest, hysteresis, remote snapshots, Telegram, run-duration stats, and retention (pruned independently per scope). Legacy single-symbol Trade List runs are tagged by an idempotent additive backfill in `database/migrate.py`.
- Tests: `tests/test_run_scope.py`.

## 🎨 UI redesign 1/5: design tokens, typography & nav chrome (#65)

- **Typography** — 14px base body; nothing below 12px (all 266 `text-[9-11px]` uses raised to `text-xs`); dim greys lifted one step (`slate-500`→`400`, `600`→`500`) and `slate-500` itself brightened for contrast on navy. Numbers are tabular app-wide (prices, P&L, confidence, hashes align).
- **Card tiers** — new `.card-primary` / `.card-secondary` / `.card-flat` and `.label-caps` utilities in `globals.css` for the page-by-page redesign that follows.
- **Nav** — primary workflows (Dashboard, Trading, Trade List, Admin) stay prominent; Alpha Analytics, News & Filings, Discovery and Health move into a **More** menu. Every destination now has a one-line plain-language description (More menu, mobile menu, tooltips) so new users can tell what each page is for. Status and auto-run countdown are one compact pill. All 8 routes remain reachable on desktop and in the narrow/mobile menu.

## 🎨 UI/UX overhaul (#63)

- **One page chrome (`PageShell`)** — single header per page (title / subtitle / actions / optional toolbar), pinned directly under the global nav (no more two sticky bars overlapping), standard `max-w-7xl` width and heading style on every page; emoji/gradient titles and the duplicate brand removed. `AppHeader` deleted.
- **Nav** — status dot now follows real pipeline state (it previously read a non-existent `last_analysis_id` and always showed Idle) including manual Dashboard runs; Discovery added; About moved to a footer link along with the disclaimer; the floating countdown card moved into the nav. Labels collapse to icons on narrower screens.
- **Dashboard (signal-first)** — signal and results lead the page; prices are a horizontal strip; Engine Config, runtime status and Signal Logic moved into a **Run settings** drawer; Analyze + auto-run countdown live in the header; Run Stats is a one-line summary; the cryptic Std/Adv toggle is a labelled *Show debug tab* checkbox. Manual runs are reported to the shared context so the auto-run timer can't start a second run on top.
- **Trading sub-tabs** — Overview / Positions / Orders / History inside every track; track selector and tabs share one toolbar. Reset moved into a ⋯ overflow menu and now requires typing `RESET` (replaces the browser confirm).
- **Admin → LLM Configuration** — new *Current setup* summary states in plain words where the pipeline runs, which stage models are set, and the cloud key/model status (including that cloud models aren't used until selected per stage when running local).

## 🔧 Fix: cloud model list (OpenRouter etc.) silently never loaded

- **Cloud models now load whenever the selected cloud provider has a saved key**, even if the local inference backend is Ollama/vLLM (hybrid setups). Previously `/config` and `/admin/models` only queried the cloud provider when `inference_backend == "openai"`, so the Admin model dropdown stayed on "Loading cloud models…" while Test Connection (a separate path) passed. (#56)
- **Errors are surfaced**: new `cloud_error` field on `/config` and `/admin/models`, shown under the model dropdown (auth failure, timeout, no models) instead of being swallowed.
- Per-provider key only — the legacy OpenAI key is no longer tried first for other providers.
- New `list_openai_models()` (GET `/v1/models` only, 60s cache). The old path sent a real chat completion on every `/config` poll.
- Admin Cloud LLM: fixed stale-closure fetch and an endless refetch loop when a provider returns zero models; the saved model stays selectable before the list loads.

## 🐳 Docker: Tailscale `sta` node + P&L stale-snapshot fix

- **Tailscale sidecar (`--profile tailscale`)** — optional container with hostname `sta` forwarding port 80 to the dashboard (`http://sta` on your tailnet). Interactive login (no auth key), state in the `ts-state` volume; app ports stay loopback-only. Anyone on the tailnet who can reach `sta` has full admin — use ACLs. See README "Remote access".
- **P&L snapshots beyond Yahoo's 60-day intraday limit** (#50) — stale trades now resolve from the daily close instead of retrying failing 15m requests every cycle.

## 📋 Trade List: company names, real reasoning, per-symbol analysis, 2x daily auto-discovery

### What Changed
- **Company names on every card** — each opportunity now shows the full company name (e.g. "TSM → Taiwan Semiconductor Manufacturing Company Limited") under the ticker. Populated at discovery time from the SEC insider signal when available, else yfinance; existing rows are hydrated on read. New `company_name` column on `trading_opportunities` (auto-migrated).
- **Real reasoning, not "Heuristic scoring"** — new **Analyze** button per card pulls fresh news for the symbol (RSS + Yahoo Finance) and runs the full backend sentiment pipeline (the same analysis a tracked symbol gets). The LLM analyst writeup and sentiment are stored back on the opportunity (`analyzed_at` column) so the trade list shows *why* the symbol was chosen. Button shows "⏳ Analyzing… (1-2 min)" while running; becomes "↻ Re-analyze" after the first pass.
- **Ratings stay a per-symbol evidence composite, not LLM confidence** — the card score recomputes on analyze from stored evidence (SEC insider buys + news articles that mention the symbol, plus SEC filings and on-market volume spikes) through the same scoring pipeline discovery uses, so each stock keeps its own differentiated rating. The raw sentiment `confidence` saturated (~0.86 for any DIRECT-coverage symbol) and flattened every card to 86; it is surfaced in the API response but no longer used as the rating.
- **Insider buy-size tiers** — larger open-market insider purchases add score points on top of the catalyst base (largest single buy wins): >$100K → +2, >$500K → +5, >$1M → +7, >$5M → +10, applied in the shared `default_score` so discovery and the trade-list composite agree. The trade-list card now shows a 💼 buy-size badge (e.g. 💼 $1.47M) colored by tier via a new `max_insider_value` field on the API.
- **Score→outcome validation loop** (`backend/scripts/score_validation.py`) — measures whether the rating actually predicts forward returns: snapshots a price baseline for every scored opportunity, computes 5/10/20 trading-day forward returns bucketed by score, and reports mean return + alpha vs QQQ. All scores are a hypothesis until this table fills with matured outcomes; run with `--fetch` once to bootstrap baselines, then periodically.
- **Alpha Analytics page now shows score validation** — replaced the (dead, unregistered) IC/attribution/perturbation page with the score→outcome dashboard: overview chips, bucket table (mean forward return + alpha vs QQQ), and a per-symbol outcomes table. Backed by the new `GET /api/v1/alpha/score-validation` endpoint; the alpha router is now actually mounted in `main.py`.
- **Auto-run scheduler** — `_score_validation_scheduler_loop` refreshes price history for every trade-list symbol daily (config: `score_validation_enabled`, `score_validation_interval_hours`, default 24h) so forward-return windows keep maturing without manual `--fetch`.
- **Inline source labels** — the signal sources (Insider Buying, News, Options Flow, …) render as chips on the card, so users don't have to open the source modal to see what drove the score.
- **2x daily auto-discovery** — new background scheduler runs the discovery pipeline every 12h (config: `auto_discovery_enabled`, `auto_discovery_interval_hours` on app_config, auto-migrated) and auto-adds new opportunities, same as the manual "Discover New" button. Discovery pipeline extracted into a shared `run_discovery_pipeline()` used by both the endpoint and the scheduler.

### Testing
- Migration applied to the live DB (4 new columns).
- Verified live: GET /trade-list returns company names; POST /trade-list/{id}/analyze ran the full pipeline on TSM (50 posts scraped, real writeup persisted); auto-discovery scheduler ran and auto-added 5 opportunities with company names.
- `tsc --noEmit` clean for trade-list page (pre-existing recharts errors in alpha/page.tsx only).

### Review follow-ups (issue #48)
- Score-validation price refresh now tops up recent bars for *all* symbols (delta pull) so forward windows keep maturing; previously symbols with any history were never refreshed.
- Blocking yfinance/SEC calls in the schedulers, discovery and `GET /trade-list` moved off the event loop (`asyncio.to_thread`); company-name lookups are capped at 10 per page load.
- Failed company-name lookups return `None` and are never cached/persisted (previously the ticker was stored as the name).
- Analyze keeps the `bullish/bearish/neutral` sentiment vocabulary instead of writing `buy/sell/hold`.
- Auto-discovery no longer re-adds symbols that are already `trading` (dedupes against watchlist + trading).
- Rebased onto main after admin-auth hardening (#45): all new routes sit behind `require_admin_token`; the score-validation page calls go through the token-injecting proxy; new schedulers are cancelled on shutdown.
- Known follow-ups: expose `auto_discovery_*` / `score_validation_*` / `auto_analyze_opportunities` in the Admin UI and move discovery/score constants into `logic_config.json`.

### Files Changed
- `backend/database/models.py`, `backend/database/migrate.py`
- `backend/services/ticker_info.py` (new)
- `backend/routers/discovery.py`, `backend/routers/trade_list.py`, `backend/main.py`
- `frontend/src/app/trade-list/page.tsx`

---

# Release Notes

## 🐛 Fixes: snapshot rerun 500, IC never operating, start_et crash, stale IC window

### What Changed
- **Snapshot rerun NameError** — `routers/analysis.py` used `market_regime_from_price_context` (consensus-signal regime throttle) without importing it; every rerun_analysis_snapshot request 500'd at `build_consensus_trading_signal`. Helper now imported alongside the other service imports. Regression test asserts the module binding.
- **IC sizing / strong-IC exemption dead** — `services/rolling_ic._paired_series` referenced an undefined `bindparam`; once a symbol had any eligible decision-log rows the query raised NameError, which `fetch_sizing_ic` swallowed into `ic_score=None / ic_strong=False`. Imported `bindparam` from SQLAlchemy — IC-based allocation and the 90th-pct derisk exemption now actually run.
- **Stale IC window for long histories** — the fetch was `ORDER BY started_at ASC LIMIT 400`, returning the OLDEST rows; the trailing window then ignored recent performance. Now fetches newest-first and restores chronological order before windowing.
- **start_et text field rendered as number** — the `text` kind fell through to the number input (browsers cleared "15:00", stored bare "14"), which persisted as `"14"` and made `_parse_et_time` raise mid-run. Frontend: dedicated text renderer for `start_et`. Backend (belt-and-suspenders): the app_config whitelist rejects any non-`HH:MM` `start_et` at save, and `_parse_et_time` falls back to 15:00 on a malformed/legacy value so a bad value can never abort a signal run.

### Testing
- New `tests/test_rolling_ic.py` (3): 500-row seed with newest-30 correlated block — trailing IC ≈ +1 (would be ≈ -1 / NameError before fixes), `fetch_sizing_ic` strong, empty-history neutral.
- Added regression tests: `routers.analysis` imports the regime helper; `_parse_et_time` tolerates bare-hour/empty garbage; app_config drops non-HH:MM `start_et` at save.
- Backend suite 179 green (2 pre-existing `praw` env failures); `next build` clean.

### Files Changed
- `backend/routers/analysis.py`, `backend/services/rolling_ic.py`, `backend/services/regime.py`, `backend/services/app_config.py`
- `frontend/src/components/admin/sections/ExecutionRulesSection.tsx`
- `backend/tests/test_rolling_ic.py` (new), `backend/tests/test_execution_rules_admin.py`, `backend/tests/test_regime_and_execution_rules.py`

---

## 🎛️ Execution Rules in the Admin Console (UI for the 4-rule refinement set)

### What Changed
- **New "Execution Rules" admin section** (sidebar: Executions Rules → separate from Trading + Execution). One screen for the whipsaw/leverage rules: **Regime Filter**, **Overnight 3x De-Risk**, **Counter-Trend Cooldown**, **Run-Length Protection**, and **IC-Based Sizing** — each block has a description, hover tooltips (`?` badges) on every field, and an *Override defaults* toggle. Blank a field to fall back to its logic_config.json default; a badge shows how many blocks are overridden.
- **Storage: one `execution_rules_json` column on app_config** (Text, nullable, auto-added by `migrate.py`). Shape: partial per-section overrides (`{"regime_filter": {"enabled": false}, ...}`). `update_app_config` whitelists keys (unknown sections/keys dropped); `config_to_dict` serializes the blob + JSON defaults for placeholders.
- **Runtime merge**: `services/regime.refresh_rule_overrides(db)` loads the blob and merges over the logic_config.json defaults into a process-wide cache; `effective_rule(section, key, default)` is now the read path for `_resolve_leverage`, the overnight de-risk gate, counter-trend cooldown, run-length protection, and IC scaling (paper_trading / signal_service / rolling_ic). Refreshed at pipeline start and at `process_signals` — an Admin save takes effect on the next analysis run, no restart.
- ponytail: the cache is process-wide + refresh-on-run, correct for the single-container deployment; revisit if the pipeline moves to a separate worker process.

### Testing
- New `test_execution_rules_admin.py` (4): blob whitelist round-trip, null-clear, serialization, and override→runtime merge. Full backend suite green (173 pass; 2 pre-existing `praw` env failures). `next build` clean.

### Files Changed
- New: `frontend/src/components/admin/sections/ExecutionRulesSection.tsx`, `backend/tests/test_execution_rules_admin.py`
- `frontend/src/app/admin/page.tsx`, `frontend/src/lib/utils/config-normalizer.ts`
- `backend/database/models.py`, `backend/database/migrate.py`, `backend/services/app_config.py`, `backend/services/regime.py`, `backend/services/paper_trading.py`, `backend/services/analysis/signal_service.py`, `backend/services/analysis/pipeline_service.py`, `backend/services/rolling_ic.py`

---

## ⚙️ Execution Refinement — Regime Throttle, Overnight 3x De-Risk, Whipsaw & Dust Guards

### What Changed
- **Regime filter for 3x ETFs.** New `regime_filter` block in `logic_config.json`. `services/regime.py` classifies the market (QQQ/SPY indicators) as choppy when the 50/200 MA spread is tight or ATR is elevated with no trend; `signal_service._resolve_leverage` downshifts entries from 3x (TQQQ/SPXL/SQQQ/SPXS) to 2x (QLD/SSO/QID/SDS) in that regime. Unknown regime fails open (no throttling). Existing 3x positions convert through the existing ticker-leverage-change path.
- **Mandatory overnight de-risk for 3x.** New `overnight_derisk` block: after `start_et` (15:00 ET), any open 3x position is force-liquidated before close unless conviction is HIGH **and** the symbol's trailing rolling IC clears its own 90th-percentile bar (`ic_strong`, new `services/rolling_ic.py` reading decision-log confidence vs. realized returns). New 3x entries are blocked after the start time. Missing IC evidence never exempts (fail-closed).
- **Conviction-based dynamic sizing.** `vol_sizing.ic_scaling` multiplies the conviction scalar by `clamp(1 + ic*sensitivity, 0.85, 1.2)`; `persistence_service` attaches per-symbol trailing IC + regime to every paper rec.
- **Run-length protection for single-stock swings.** New `run_length_protection` block: HIGH-conviction equities (NOW/NET/NVDA-style, excluding the ETF families in `INSTRUMENT_SPECS`) convert to a widened ATR trailing stop on take-profit breach instead of the fixed 3% close, letting momentum compound.
- **Counter-trend cooldown.** New `counter_trend_cooldown` block: 2 consecutive stop-outs in one direction within 5 days ⇒ 72h signal-generation cool-off for that symbol+direction.
- **Order/dust guardrails.** Broker dispatch skips opens under `min_trade_size_usd` and suppresses redundant market opens within a 120s DB-backed window (`alpaca_orders.created_at`), process-safe across restarts.
- Backtest/perturbation verification: `VectorBTBacktester.backtest(regime_filter=...)` masks choppy windows; `optimization.max_day_trades_in_rolling_window` (PDT helper); `run_perturbation` reports a same-symbol opposite-direction churn proxy. (The installed vectorbt 1.0 dropped the v0.x `Positions.from_dataframe` API, so the verification tests run a self-contained pandas harness that applies the identical regime mask — engine migration is tracked separately.)

### Testing
- New `backend/tests/test_regime_and_execution_rules.py` (22) + `backend/tests/test_backtest_leverage_regime.py` (4) — all pass; existing paper-trading / churn / flip / leverage suites stay green (169 pass; 2 pre-existing `praw` env failures).

### Config Changes
- `logic_config.json`: new `regime_filter`, `overnight_derisk`, `counter_trend_cooldown`, `run_length_protection` blocks; `vol_sizing.ic_scaling`. All thresholds live in config — nothing hardcoded.

### Files Changed
- `backend/services/regime.py` (new), `backend/services/rolling_ic.py` (new)
- `backend/services/paper_trading.py`, `backend/services/analysis/signal_service.py`, `backend/services/analysis/persistence_service.py`, `backend/services/analysis/stream_service.py`, `backend/routers/analysis.py`
- `backend/services/analysis/perturbation.py`, `backend/services/backtesting/optimization.py`, `backend/services/backtesting/vectorbt_engine.py`, `backend/config/logic_config.json`
- `backend/tests/test_regime_and_execution_rules.py` (new), `backend/tests/test_backtest_leverage_regime.py` (new)

---

## 🛡️ Churn Guards in the Admin Console

### What Changed
- **Churn Protection controls landed in Admin → Trading Behavior.** Four new DB-backed toggles/inputs (blank = logic_config.json default):
  - `entry_confirmation_runs_required` — consecutive same-direction runs needed before entry/flip (default 3, from `entry_confirmation`)
  - `reentry_no_flip_minutes` — no flip-back window (default 60)
  - `same_day_no_rebuy_minutes` — same-day re-buy at ≈ exit price guard (default 60)
  - `trailing_warmup_minutes` + `trailing_min_favorable_move_pct` — trailing-stop arming guard (default 30 min / 0.5%)
- Backend: 5 new nullable `app_config` columns (`migrate.py` auto-adds), normalize + serialize wiring, and `paper_trading.py` churn-guard helpers now read DB overrides (fallback to JSON).
- Frontend: `TradingBehaviorSection` gets a **Churn Protection** panel (grid of number inputs, placeholder shows the JSON default); `config-normalizer.ts` types + empty-config defaults.

### Testing
- Backend 35 pass (churn guards + flip + opening range + paper trading). Migration adds the 5 columns to the live DB.
- `next build` clean (2 pre-existing recharts type errors in alpha/page.tsx unaffected).

### Files Changed
- `frontend/src/components/admin/sections/TradingBehaviorSection.tsx`, `frontend/src/lib/utils/config-normalizer.ts`
- `backend/database/models.py`, `backend/database/migrate.py`, `backend/services/app_config.py`, `backend/services/paper_trading.py`
- `REFERENCE.md`

---
# Release Notes — 2026-08-25

## 🌅 Opening Range (ORB) Guard — Curb First-15-Minute Opening Churn

### What Changed
- **No new exposure during the market-opening bump.** New `opening_range` block in `logic_config.json` (enabled, `wait_minutes` 15, `range_minutes` 15, `min_break_pct` 0.2%, `high_override` true). `process_signals` now blocks new entries, direction-flip re-entries, and accumulation during the first N minutes after 9:30 ET — the highest-noise part of the session. Existing positions are untouched: stop-loss, take-profit, trailing stops, HOLD closes, and flip closes all still run during the wait.
- **Opening Range Breakout context after the wait.** Once the range forms (high/low of the first 15 minutes of 5m bars, fetched per (symbol, day) and cached), entries whose direction is *against* the opening break are skipped unless HIGH conviction overrides (`high_override`). Price inside the range = neutral, no block. Data errors fail open (never block trading on a missing price feed); pre-market / after-hours / overnight sessions are never gated.
- **Observable.** Skipped signals record `action: skipped` with `reason: opening_wait | opening_range_against` and an `opening_range` payload (range high/low, price side, minutes since open) on the action summary, plus `[paper]` logs.

### Testing
- New `backend/tests/test_opening_range.py` (12 tests: wait window, against-break blocking both sides, HIGH override, fail-open on missing data/zero price/disabled config, session scope). `test_paper_trading.py`, `test_flip_management.py`, `test_paper_trading_enforcement.py` pass.

### Files Changed
- `backend/config/logic_config.json`; `backend/services/paper_trading.py`; `backend/tests/test_opening_range.py`, `backend/tests/conftest.py`; `REFERENCE.md`

---

## 📈 Trade List & News: Symbol-Filtered News, Source Details, Insider Materiality, Trade Churn Reduction

### What Changed
- **"View News" now filters to the clicked symbol.** The News page reads `?symbol=` from the URL (wrapped in Suspense); the news API filters RSS articles and Truth Social posts by symbol via ticker extraction over a recent ~3,000-article window, and EDGAR filings by column. `NewsFilter` always includes the looked-up symbol in the dropdown.
- **Source detail modal.** The source count on a trade-list row (e.g. "1 source") is now clickable and opens a modal showing, per source, its label, description, scoring weight, and the actual evidence items. Backed by new `GET /api/v1/trade-list/{id}/sources`. NEWS evidence is anchored to `opportunity.added_at` so it reflects the article set at discovery time; the source (e.g. Truth Social) predicate is applied before the window limit so views aren't wrongly empty.
- **Material + visible SEC insider buys.** `sec_insider` config in `logic_config.json` makes insider materiality config-driven (`min_purchase_value` $100K, C-suite/director required, lookback, max_signals). Every discovery run now persists material OpenInsider buys to a new `insider_signals` table (dedup by unique_key), so the SEC source/link stays visible after OpenInsider's rolling window moves. News page surfaces them (incl. `source=insider` filter).
- **Stop churning sub-dollar trades (Choice B).** `min_trade_size_usd` ($50) floors entries so wins/losses are at least ~$1 (skipped if the portfolio cap can't fit); `min_stop_loss_pct` (2%) floors the fixed, adaptive, and urgency stops; `flip_management` makes LOW/MEDIUM conviction flips hold the position (stay the course, window refreshed capped at 240 min, trailing baseline reset) while HIGH / strong-MEDIUM flips still close early and flip. Stop-loss/take-profit are now evaluated before flip handling.

### Testing
- Backend unit/integration suites pass (`test_flip_management.py`, `test_news_symbol_filter.py`, paper-trading, sentiment, analysis).
- `npm run build` clean; `/news`, `/trade-list`, `/trading` prerender.

### Files Changed
- `frontend/src/app/news/page.tsx`, `news/components/NewsFilter.tsx`, `news/components/NewsList.tsx`, `trade-list/page.tsx`, `trade-list/components/SourceDetailModal.tsx`, `trading/page.tsx`
- `backend/routers/news.py`, `trade_list.py`, `discovery.py`; `services/data_ingestion/sec_insider_client.py`, `services/paper_trading.py`, `services/sentiment/engine.py`; `config/logic_config.json`; `database/models.py`, `database/migrate.py`; new tests `backend/tests/test_flip_management.py`, `test_news_symbol_filter.py`

---

## 🔧 Discovery "Discover New" Button + Auto-Add Reliability

Follow-up hardening of the automatic ticker discovery feature after end-to-end testing.

### What Changed
- **"Discover New" button now populates the list in place** (`frontend/src/app/trade-list/page.tsx`). Previously it did `window.open('/api/v1/discover', …)`, dumping raw JSON in a new tab and never refreshing the trade list — auto-added opportunities only appeared on the next 2-minute poll. It now `fetch`es the endpoint and calls `fetchTradeList()` immediately, with a disabled "⏳ Discovering…" state and error-banner surfacing on failure.
- **Correct trailing-slash path.** The button (and any client) now calls `/api/v1/discover/?auto_add=true` directly instead of relying on FastAPI's 307 redirect from the slash-less form.
- **Unified `AggregatedSignal` type.** `backend/services/risk/pump_dump_detector.py` defined its own structurally-duplicated `AggregatedSignal`; it now imports the canonical one from `services.analysis.signal_aggregator`, so `aggregate_signals()`, `check_pnd_flags()`, and `default_score()` share a single type instead of relying on duck-typing.

### Testing
- Verified live: `discover_opportunities(min_score=0, auto_add=True)` processed 100 articles, extracted 151 tickers, fetched 3 SEC insider signals, scored and auto-added 20 opportunities; `trading_opportunities` watchlist count confirmed at 20.
- Confirmed `AggregatedSignal` is a single identity across all three modules (`A is B is C == True`).

### Known Behavior
- At the default `min_score=30`, only catalyst-backed (e.g. SEC insider) opportunities pass; news-only signals score ~10–14 and are intentionally filtered as social-only noise. When the SEC/OpenInsider feed times out, a discovery run can legitimately return zero opportunities. Surfacing that fetch failure in the UI is a recommended follow-up.

### Files Changed
- `frontend/src/app/trade-list/page.tsx` — in-place discovery refresh, trailing-slash fetch, discovering state
- `backend/services/risk/pump_dump_detector.py` — import canonical `AggregatedSignal`, remove duplicate definition

---

## 🎯 Major Fix: "Start Trading" Button Now Actually Works!

### What Changed
The "Start Trading" button in the Trade List page was broken — it updated the status but **didn't actually add symbols to the tracking list**. Now it works properly!

### What "Start Trading" Does Now:
When you click "Start Trading" on any symbol, it:
1. ✅ **Adds the symbol to tracked symbols** — The analysis pipeline will now include it
2. ✅ **Downloads price history** — Gets historical data for backtesting  
3. ✅ **Generates search keywords** — Creates terms for sentiment analysis
4. ✅ **Handles duplicates gracefully** — If the symbol is already being tracked, it merges instead of throwing an error

**Before:** Clicking "Start Trading" just changed the status in the list but didn't actually track the symbol.
**Now:** The symbol is immediately added to your tracked list and will be analyzed in the next run.

### Removed Features:
- **Discovery page removed** — The `/discovery` page was removed to simplify the app. All functionality is now available through the Trade List.

### Bug Fixes:
- **Fixed 500 error** when clicking "Start Trading" — Added proper error handling
- **Fixed duplicate trading entries** — Prevents multiple "trading" entries for the same symbol
- **Fixed navigation** — Removed broken Discovery link from the header

---

## 🎉 Major Feature: Automatic Ticker Discovery & Trade List Management

### SignalScope Integration Complete
Successfully integrated **SignalScope's automatic ticker discovery system** into Sentiment Trading Alpha. The system now automatically discovers trading opportunities from news articles and SEC filings without requiring users to manually specify ticker symbols.

---

## What's New

### 1. Automatic Ticker Discovery (Phase 1-4 Complete)

**Phase 1: Ticker Extraction Module** ✓
- Automatically extracts ticker symbols from unstructured news text
- Filters out 200+ blacklisted words (English words, ETFs, crypto, etc.)
- Handles cashtag format ($AAPL)
- **31 unit tests** - ALL PASSING
- Tested on 50+ real news articles: **221 tickers discovered automatically**

**Phase 2: Signal Sources** ✓
- **SEC Insider Client**: Fetches insider trading data from OpenInsider.com
  - Filters for C-suite/director purchases ≥ $50K
  - Successfully fetched 3-4 insider purchases in testing
- **Reddit Client**: Scans 17 subreddits for stock mentions (optional, requires API credentials)
- **Signal Aggregator**: Aggregates raw signals by ticker symbol
  - Calculates velocity, momentum, source diversity
  - Successfully aggregated 101 tickers from 175 signals

**Phase 3: Scoring & Risk Management** ✓
- **Pump & Dump Detector**: 11-flag rule-based detection system (no AI required)
  - Filters out scam stocks before recommendations
  - All tests passing
- **Advanced Scorer**: AI scoring system with Ollama integration
  - Heuristic fallback scoring
  - Social-only cap at 50/100
  - Ollama integration tested and working
- **Scoring Service**: Combines P&D detection + scoring
  - Full pipeline working

**Phase 4: API & Frontend** ✓
- **Discovery API**: `GET /api/v1/discover` endpoint
  - Returns ranked opportunities with scores (0-100)
  - Filters by minimum score, maximum results
  - Execution time: **0.2 seconds**
- **Discovery Frontend Page**: `/discovery`
  - Displays ranked opportunities with scores
  - Shows sentiment, reasoning, signal counts
  - Highlights pump-and-dump risks

### 2. Trade List Management (NEW)

**Backend API** ✓
- `POST /api/v1/trade-list/add` - Add opportunity to watchlist
- `GET /api/v1/trade-list/` - View trade list with filters
- `DELETE /api/v1/trade-list/{id}` - Remove from list
- `PUT /api/v1/trade-list/{id}/status` - Update status (watchlist/trading/closed)
- `GET /api/v1/trade-list/summary` - Get summary statistics

**Frontend Pages** ✓
- **Discovery Page** (`/discovery`): Added "📝 Add to Trade List" button to each opportunity
- **Trade List Page** (`/trade-list`): New page to manage trading opportunities
  - View watchlist, active trades, and closed trades
  - Update status (start trading, close)
  - Remove opportunities
  - Summary statistics (total opportunities, average score, etc.)

**Database Model** ✓
- New `TradingOpportunity` model with fields:
  - symbol, score, sentiment, reasoning
  - source_count, signal_count, flags
  - status (watchlist/trading/closed)
  - Unique constraint to prevent duplicates

### 3. Removed Google News as News Source

**Reason**: Google News RSS feeds returning 503 errors consistently

**Changes Made**:
- Disabled all Google News RSS sources in `backend/config/news_sources.py`
- Removed Google News resolver calls in `backend/services/data_ingestion/worker.py`
- System now uses only direct RSS feeds (10 sources enabled):
  - CNBC, Yahoo Finance, Seeking Alpha, MarketWatch, Investing.com
  - CoinDesk, Cointelegraph, Bitcoin Magazine
  - Federal Reserve, SEC
  - (Reuters, Bloomberg, ECB, etc. disabled due to no free RSS)

### 4. Bug Fixes

**Fixed: Auto-Analysis Scheduler NameError** ✓
- Added missing `request_id` generation in `_auto_analysis_scheduler_loop`
- Prevents `NameError: name 'request_id' is not defined` error

**Added: Clear Analysis Lock Endpoint** ✓
- New endpoint: `POST /api/v1/admin/clear-analysis-lock`
- Allows clearing stale analysis locks when runs crash or get stuck
- Returns success/error message

---

## Test Results

### Phase 1-3 Tests:
- ✅ 31/31 unit tests passing (ticker extraction)
- ✅ 3/3 integration tests passing (P&D + scoring)
- ✅ Full pipeline test with real data successful

### Real-World Validation:
- ✅ 174-221 tickers discovered from news database
- ✅ 4 SEC insider signals fetched
- ✅ 101 tickers aggregated and scored
- ✅ Execution time: **0.2 seconds** (very fast!)

### Discovery API Test:
```
GET /api/v1/discover?min_score=30&max_results=10
Status: 200 OK
Response:
  - Total articles processed: 100
  - Tickers discovered: 174
  - Opportunities found: 3
  - Execution time: 0.2s
  - Top opportunity: TSM (55/100, insider catalyst)
```

---

## Database Changes

### New Table: `trading_opportunities`
```sql
CREATE TABLE trading_opportunities (
  id INTEGER PRIMARY KEY,
  symbol VARCHAR(10) NOT NULL,
  score INTEGER NOT NULL,
  sentiment VARCHAR(20) NOT NULL,
  reasoning TEXT,
  source_count INTEGER DEFAULT 0,
  signal_count INTEGER DEFAULT 0,
  is_pump_and_dump BOOLEAN DEFAULT 0,
  flags JSON DEFAULT '[]',
  sources JSON DEFAULT '[]',
  added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  status VARCHAR(20) DEFAULT 'watchlist',
  notes TEXT,
  UNIQUE(symbol, status)
);
```

### Migration:
Run `python backend/database/migrate.py` before starting the backend.

---

## Configuration Changes

### Recommended `logic_config.json` Additions:
```json
{
  "auto_discovery": {
    "enabled": true,
    "min_score": 30,
    "max_daily_discoveries": 20,
    "sources": {
      "reddit": {
        "enabled": false,
        "client_id": "",
        "client_secret": ""
      },
      "sec_insider": {
        "enabled": true
      }
    }
  }
}
```

### Environment Variables (Optional):
- `REDDIT_CLIENT_ID` - For Reddit signal source
- `REDDIT_CLIENT_SECRET` - For Reddit signal source

---

## Files Created/Modified

### New Files (Backend):
1. `backend/services/data_ingestion/ticker_extractor.py`
2. `backend/services/data_ingestion/reddit_client.py`
3. `backend/services/data_ingestion/sec_insider_client.py`
4. `backend/services/analysis/signal_aggregator.py`
5. `backend/services/risk/pump_dump_detector.py`
6. `backend/services/scoring/advanced_scorer.py`
7. `backend/services/scoring/ollama_client.py`
8. `backend/services/scoring/scoring_service.py`
9. `backend/routers/discovery.py`
10. `backend/routers/trade_list.py`

### New Files (Frontend):
11. `frontend/src/app/discovery/page.tsx`
12. `frontend/src/app/trade-list/page.tsx`

### Modified Files:
- `backend/database/models.py` (added TradingOpportunity model)
- `backend/main.py` (registered discovery and trade_list routers)
- `backend/config/news_sources.py` (removed Google News sources)
- `backend/services/data_ingestion/worker.py` (removed Google News resolver)
- `backend/routers/config.py` (added clear-analysis-lock endpoint)

### Test Files:
- `backend/tests/test_ticker_extractor.py` (31 tests)
- `backend/tests/test_phase3_integration.py` (3 tests)

---

## Next Steps (Optional Enhancements)

1. **Get Reddit API credentials** - Enables Reddit signal source (high-value)
2. **Add more signal sources** - Twitter, StockTwits, Options flow
3. **Improve scoring accuracy** - Train ML model on historical data
4. **Add fundamentals data** - Fetch price, market cap, short interest
5. **Production deployment** - Add authentication, rate limiting, caching

---

## Breaking Changes

None - All changes are backward compatible.

---

## Upgrade Instructions

1. Pull the latest code
2. Run database migration: `python backend/database/migrate.py`
3. Restart the backend server
4. (Optional) Configure Reddit API credentials for enhanced signals
5. Visit `/discovery` to see automatically discovered opportunities

---

# Release Notes — 2026-07-24

## Fix: Google News RSS 503 Service Unavailable Errors

Google News RSS feeds started returning 503 Service Unavailable errors, causing spam in logs and failed news ingestion.

### Root Cause
Google is deprecating/throttling their RSS search API (`news.google.com/rss/search`). All requests return 503 errors.

### Changes Made

**1. Disabled all Google News RSS sources** (`backend/config/news_sources.py`)
- Set `enabled=False` on all Google News RSS sources (18 sources across 12 categories)
- Categories affected: markets, forex, central_banks, bonds, commodities, economic, ipo, derivatives, fintech, institutional, gcc, analysis
- Added working alternative RSS feeds:
  - Financial Times: `https://www.ft.com/rss/world`
  - BBC Business: `http://feeds.bbci.co.uk/news/business/rss.xml`
  - Al Jazeera Business: `https://www.aljazeera.com/xml/rss/all.xml`

**2. Added graceful 503 handling** (`backend/services/data_ingestion/parser.py`)
- RSS parser now detects 503 errors and logs them as `[SKIPPED]` instead of `[ERROR]`
- Prevents log spam and allows system to continue operating

**3. Added graceful 503 handling** (`backend/services/web_research.py`)
- `_fetch_query_results()` now catches 503 errors and returns empty results
- Prevents web research from crashing when Google News RSS fails
- Logs skipped queries with `[SKIPPED]` prefix

**4. Updated documentation** (`backend/config/news_sources.py`)
- Updated module docstring to explain Google News RSS deprecation
- Marked all Google News sources as disabled until alternatives found

### Config Changes
- `logic_config.json`: No changes
- News sources: 14 direct RSS feeds now enabled, 18 Google News feeds disabled

### Testing
- Verified all edited files have valid Python syntax (`py_compile`)
- Enabled sources count: 14 (all direct RSS, no Google News)

---

## Release Notes — 2026-07-22

## Fix: Backend Test Failures (Groups A-E)

Fixed all 8 backend test failures. Tests now pass (93 passed, 2 skipped).

### Decision: min_same_day_exit_edge_pct = 0.5%
- Changed from 1.0% (config) / 0.0% (test) to 0.5%
- Rationale: Avoid premature exits on noise, but allow exits if meaningful edge exists

### Groups Fixed

**Group A — Missing test dependency (2 fixes)**
- Installed `pytest-asyncio` for async test support
- Created `backend/pytest.ini` with `asyncio_mode = auto`
- Marked `test_edgar_llm_read.py` tests to skip (they hit live SEC EDGAR API)

**Group B — Wrong path assertion (1 fix)**
- Fixed `test_edgar_smoke.py::test_api_imports` to build FastAPI app and test prefixed routes
- Tests now verify `/api/v1/edgar/filings`, `/api/v1/edgar/poll`, etc. are properly wired

**Group C — Module-level state leaking (2 fixes)**
- Added `backend/tests/conftest.py` with autouse fixture to clear module-level dicts
- Resets `_cron_overlap_keys`, `_cron_overlap_underlying_keys`, `_last_order_times` between tests
- Fixes `test_spy_short_leverage_upgrade_is_not_treated_as_direction_flip` and `test_min_same_day_exit_edge_does_not_block_same_day_loss_cut`

**Group E — Proxy terms check and env var cleanup (2 fixes)**
- Fixed `_build_symbol_specific_news_context` to warn when posts don't match proxy terms
- Fixed `test_secret_store.py` to clear environment variable fallbacks

### Config Changes
- Added `pytest-asyncio>=0.21.0` to `requirements.txt`
- Created `backend/pytest.ini` for pytest configuration
- `logic_config.json`: `min_same_day_exit_edge_pct` changed from 1.0 to 0.5

---

## Fix: Trade Retention Decoupled from Analysis Retention — Forward-Return Horizons Now Reachable

The `/alpha` analytics (Information Coefficient, attribution, sensitivity/perturbation) showed no data for any horizon beyond `1h`. Root cause was not in the alpha code at all: `prune_saved_analyses` hard-deleted every `Trade`, `TradeSnapshot`, and `TradeExecution` belonging to any analysis outside the newest `snapshot_retention_limit` runs (default **12**). At a 30-minute analysis cadence that is a ~6 hour window, so a `1d`/`3d`/`1w` snapshot could never resolve before its parent trade was erased.

Evidence at time of diagnosis: 70,216 `decision_log_symbol` rows, but only **6 trades** and **5 snapshots — all `1h`**, with trade IDs already past 457 (≈450 trades created and destroyed).

### What Changed
- **`prune_saved_analyses` no longer touches trade history** — it prunes only `AnalysisResult` and `TradingSignal`. Analysis snapshots are large blobs worth pruning aggressively; trade rows are tiny and are the only record of realized forward returns.
- **New `prune_stale_trades`** — time-based retention keyed on `Trade.recommended_at`, so the window is expressed in the same units as the horizons it must outlive. Deletes in chunks of 500 to stay under SQLite's variable limit, and also cleans `TradeClose` (which the previous code leaked).
- **New `trade_retention_days` config** — default **90**, clamped to 14–3650. The 14-day floor guarantees the window always exceeds the longest tracked horizon (`1w`), so a trade can never be deleted before its final snapshot has had a chance to resolve.
- **Trades may now outlive their parent analysis**, leaving a dangling `analysis_id`. Safe here: SQLite FKs are not enforced (no `PRAGMA foreign_keys=ON`), and the only reader walks analysis → trade, so orphans are simply not listed.

### Perturbation / Sensitivity Panel
- **Added the `1h` horizon** to `_VALID_HORIZONS`, the perturbation defaults, and the IC fetch — previously the only horizon with data was excluded from every query, so the panel filtered to zero rows and rendered `—` everywhere.
- **`sample_count_by_horizon`** per scenario and **`snapshots_available_by_horizon`** at top level — an empty join and a genuine zero return are no longer displayed identically. The UI now shows `no data` vs `+1.23% (n=5)`.
- **Surfaced the 500-row sampling cap** via `rows_available` / `sample_limit` / `sample_truncated` — the panel reported "160 signals fired" when it had silently sampled 500 of 70,216 eligible rows.
- **Banner naming horizons with zero matured snapshots**, explaining that trade rows are pruned once outside the retention window.

### Fix: `/alpha` White-Screen on Backend Hiccup
`load()` called `.json()` without checking `res.ok`, so the BFF's 503 error body (`{error: ...}`) was stored as chart data and `attrData.by_event_type.length` threw `Cannot read properties of undefined`. Any backend blip took the entire page down. Now surfaces an explicit "Backend unreachable" message, with defensive optional chaining at the `attrData` render sites.

### Known Limitation
The three perturbation scenarios currently report identical signal counts. This is correct, not a bug: the sampled `blended_directional_score` values cluster on a small set of discrete values and none fall inside the ±N% band swept around the live entry threshold, so no row changes side. Making the test genuinely sensitive would require perturbing `policy_signal_threshold` or logging the pre-gate continuous score — deferred.

### Files Changed
- `backend/services/analysis/persistence_service.py` — decoupled pruning; added `prune_stale_trades`
- `backend/services/app_config.py` — `trade_retention_days` + `DEFAULT`/`MIN`/`MAX` constants, load/update/payload plumbing
- `backend/database/models.py` — `AppConfig.trade_retention_days` column
- `backend/database/migrate.py` — additive `trade_retention_days` migration
- `backend/services/analysis/perturbation.py` — `1h` horizon, `SAMPLE_LIMIT`, sample/availability counts
- `backend/routers/alpha.py` — `1h` in `_VALID_HORIZONS` and perturbation defaults
- `frontend/src/app/alpha/page.tsx` — response-driven horizons, no-data labelling, sampling banner, 503 crash fix
- `.gitignore` — ignore `backend.log` and stray `nul`

### Config Changes
- `app_config.trade_retention_days` — new, default `90`, range 14–3650. No `logic_config.json` changes.

### Migration
Run `python backend/database/migrate.py` before starting the backend.

---


