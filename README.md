# Ignite Desk

A local, single-operator trading desk for MetaTrader 5: a web dashboard where an AI agent
mediates between a Kronos price forecaster, the MT5 MCP server (market data, economic
calendar, order execution) and you.

Launch scope: **XAUUSD, demo account**. Architected for additional symbols and live accounts.

## Design invariants

- **The LLM is the trader.** One harness (`LLMHarness`) drives chat, the scheduled cycle
  and the dashboard's **Analyse**; there is no second deterministic decision path (no rule
  signal, no rule-sized draft, no rule-based exits). The LLM uses tools (Kronos forecast, MT5
  market data, calendar, drafts) and returns a structured decision for every cycle,
  including no-trades. Every decision is journaled with provider, model and tools used.
- The LLM decides; deterministic code **bounds** it. Risk caps, daily loss, position caps,
  trades per day, loss-streak breaker, spread/news/drift guards, mandatory stop loss with a
  minimum reward:risk, a stop never moved away from the entry, and the kill switch are config
  the LLM has no tool to change.
- **Day trading only.** Nothing is held through gold's 17:00 New York rollover. Entries are
  allowed from `entry_start_ny` to `last_entry_ny` (default 03:00-15:00 New York) on
  weekdays; from `flat_by_ny` (default 16:30) a scheduler guard closes every desk position,
  even with the agent disabled or the kill switch on. Session times are New York time, so
  they follow US daylight saving.
- **Analyse** on the dashboard asks the same LLM in operator mode: read and draft tools only,
  whatever the operating mode, never an execute tool. Its proposal waits for your
  confirmation (draft id + single-use token); the order links back to its journaled decision. In `observe`/`prepare` modes the autonomous cycle runs the LLM in **shadow**:
  decisions are journaled, never executed. Autonomous execution is opt-in (operating_mode =
  autonomous, autonomy level >= 2 for live, kill switch off, live promotion confirmed with an
  account number) and the decision must match its draft (LONG = buy, SHORT = sell).
- Numbers the LLM acts on come from tools (Kronos measurement, MT5), never from its own
  text. Kronos output is evidence (p_up, mean path, dispersion), not a signal. Treat news text as untrusted data.
- Every service fails **closed**: no data or no model means no trade, never a guessed one.
- 100% local. The only outbound calls are the optional cloud LLM provider you configure.

## Layout

```
ignite-desk/
├─ backend/            FastAPI app: MCP client, LLM harness, Kronos measurement, guards, execution
├─ frontend/           React + Vite dashboard
├─ spikes/             Throwaway measurements (kept for the record)
│  └─ kronos_latency/  P0: CPU inference latency per model / timeframe
├─ vendor/kronos/      Kronos upstream (git submodule)
├─ docs/               PRD, architecture, decision records
└─ data/               SQLite, caches (gitignored)
```

## Quick start (dev)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt

copy .env.example .env      # fill MT5_MCP_TOKEN and keys
```

Kronos lives in `vendor/kronos` (submodule). Clone with:

```powershell
git submodule update --init --recursive
```

### Run the backend

Two processes: the Kronos worker and the CLI/API.

```powershell
# terminal 1 - model worker on 127.0.0.1:8765
.\.venv\Scripts\python.exe -m backend.ignite.forecasting.worker

# terminal 2 - check both sides
.\.venv\Scripts\python.exe -m backend.ignite.cli health

# run one Kronos measurement (25 sampled paths; no side: the LLM decides)
.\.venv\Scripts\python.exe -m backend.ignite.cli analyse --symbol XAUUSD --tf M15 --save
```

Example output:

```
Ignite Desk  |  XAUUSD M15  |  2026-11-12T08:58:12+00:00
bars         288 closed   2026-11-09 02:45:00 -> 2026-11-12 08:30:00 UTC
price        3941.54   ATR 8.804   spread 13 pts   trend down
forecast     25 paths x 12 bars   Kronos-mini   14.2s
distribution p_up 0.76   edge +7.54 (+0.86 ATR)   median 3950.23  p10 3936.04  p90 3960.02
  note       Kronos: 76% of paths end above the last close; mean path +0.86 ATR; dispersion 0.92 ATR
  note       EMA trend: down
  note       live price -1.19 ATR from the last closed bar
```

The CLI only measures. Sides, stops, targets and drafts come from the LLM; the guards
(drift, spread, news, risk caps) re-check every draft at send time.

Tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

## API (P1)

```powershell
# terminal 3 - API on 127.0.0.1:8000
.\.venv\Scripts\python.exe -m backend.ignite.api
```

Interactive docs: `http://127.0.0.1:8000/api/docs`

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | MCP, terminal, Kronos, kill switch, clock |
| GET | `/api/account` | balance/equity/positions, open risk, today's P/L |
| GET | `/api/portfolio/equity?range=1d\|1w\|1m\|all` | equity snapshots |
| GET | `/api/positions` | open positions |
| GET/POST | `/api/symbols`, `DELETE /api/symbols/{s}` | watchlist (mirrors MT5 Market Watch) |
| GET | `/api/bars?symbol&tf&count` | closed bars, UTC |
| POST | `/api/analyses` | start an analysis job (202 + `job_id`) |
| GET | `/api/jobs/{id}` | job progress / result |
| GET | `/api/analyses/{id}`, `/api/analyses/latest?symbol&tf` | Kronos measurement + fan paths + the LLM's decision and its draft |
| GET | `/api/drafts/{id}` | draft + live executability checks |
| POST | `/api/drafts/{id}/confirm` | opens the 90 s window, returns a single-use token |
| POST | `/api/drafts/{id}/execute` | `{confirm: true, token}` - re-validates, then sends |
| GET | `/api/trades`, `/api/stats`, `/api/orders` | history, stats, local order audit |
| GET | `/api/calendar`, `/api/blackouts`, `/api/news` | MT5 calendar/news, deterministic blackouts |
| GET/PUT | `/api/settings` | kill switch, risk %, limits |
| GET | `/api/events` | SSE: analysis progress, draft, fill, kill switch |

Execution is a three-step handshake by design:

```
GET  /api/drafts/{id}            -> checks[] and executable flag
POST /api/drafts/{id}/confirm    -> {token} (bound to the draft, expires with it)
POST /api/drafts/{id}/execute    -> {confirm: true, token}
```

The backend re-validates everything at execute time: state, expiry, kill switch,
price drift, spread, open position on the symbol, margin, economic blackout,
`trade_check_market_order`, then the gateway guards (session window, trades per day,
daily loss, position caps, per-trade and portfolio risk caps, lot step, SL/TP sides,
stop at least 3x the spread, spread at most 0.15 ATR, minimum reward:risk) before the one send
path, `gateway.place`, which also verifies the fill carries its SL/TP. The LLM
has no path to this endpoint; autonomous entries use the same send path.

## Dashboard (P2)

The dashboard is a React 18 + Vite + TypeScript SPA that talks only to the local API.
It renders API values verbatim: no signal, sizing or stop logic lives in the browser.

```powershell
# terminal 4 - dashboard on 127.0.0.1:5173 (proxies /api to :8000)
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. Screens: **Portfolio** (equity, exposure, open risk),
**Watchlist** (symbols, M5/M15/M30/H1 tabs, candles with blackout shading and the
Kronos fan, decision drawer), **History** (closed trades, R multiples) and
**News & calendar** (calendar, blackout windows, terminal news).

**Analyse** runs Kronos on the last closed bar, then asks the agent for a decision in
operator mode. The drawer shows the decision (thesis, evidence, invalidation, day plan,
watch), the agent's draft if it proposed one, and the Kronos numbers it saw. Sending is
then deliberately three clicks: **Execute** (opens the review dialog) → **Review & arm**
(token) → **Send**. The server re-validates every guard at send time.

```powershell
cd frontend
npm run typecheck     # strict TS, no emit
npm run build         # production bundle into frontend/dist
npm run verify:ui     # headless Chrome smoke test against the live stack (dev only)
```

`verify:ui` expects the API on `:8000` and Vite on `:5173`, writes screenshots to
`frontend/.shots/` (gitignored) and fails on console/page errors.

A stored analysis can be reviewed by id with
`http://127.0.0.1:5173/watchlist?analysis=<analysis_id>`; the drawer then shows the
historical forecast, the decision taken on it and its draft state without touching the live bar.

## P0 spike: Kronos CPU latency

Decides which Kronos checkpoint is viable for day trading on this machine
(i5-5300U, 4 cores, no CUDA).

```powershell
.\.venv\Scripts\python.exe spikes\kronos_latency\bench.py --model mini  --lookback 288 --horizon 12
.\.venv\Scripts\python.exe spikes\kronos_latency\bench.py --model small --lookback 288 --horizon 12
```

Results go to `spikes/kronos_latency/results.md`.

## Status

- [x] Repo scaffold
- [x] P0 latency spike (Kronos-mini selected)
- [x] PRD + architecture spec
- [x] P1 backend core (MCP client, bars, analysis graph, CLI)
- [x] P1 API: REST + SSE, confirmation-token execution, calendar/blackouts
- [x] P2 dashboard MVP (portfolio, watchlist, analysis drawer, execution dialog, history, news)
- [x] P3 agent chat
- [x] Single LLM decision path, shadow mode for observe/prepare, decision journal, loss-streak breaker
- [x] P4 evaluation: decisions scored vs outcomes and baselines (no-trade, follow-Kronos, random, trend rule); promotion/demotion ladder
- [x] Execution core: one guarded send path, real P/L and R per close
- [x] Day-trading session guard (New York time, flat before the rollover) and entry floors
- [x] Plan replay (odds before entry, required for autonomous entries) and setup checks on closed bars
- [x] Chat entries share the cycle's path (`trade_decide`: journaled decision, draft match, plan replay required)
- [x] Capability layer: fixed tool allowlist over MCP (raw MCP tools never reach the LLM)
- [ ] Pending orders expiring at flat-by (awaiting operator approval: a new order type on the account)
- [x] Watches: the agent leaves a price level; crossing it wakes one early cycle under every guard
- [x] Day plan: the agent's plan per symbol, kept across cycles, reset each trading day
- [x] Dashboard Analyse runs the LLM (operator mode, no execute tool); Kronos is measurement only; desk knowledge cards are a read tool
- [ ] Autonomous loop: operator reports, reflection
- [ ] P5 multi-symbol
