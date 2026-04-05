# TradeTwin — MT5 trade copier backend (v1, CSV)

## What this project does

**TradeTwin** is the **middle layer** between a **master** MetaTrader 5 account and one or more **follower** MT5 accounts. This repository is **only the Python server** — not the Expert Advisors. You run **two kinds of EAs** in MT5:

1. **Master-mode EA** — when the master opens, modifies, or closes a trade, it sends JSON to this server with **`POST /trade-event`**.
2. **Client-mode EA** — each follower periodically calls **`GET /client-actions/<its_account_login>`**. If work is waiting, the EA executes the action on the follower account, then reports **`POST /client-actions/confirm`** (**SUCCESS** or **FAILED** + follower ticket).

The server:

- **Records** every master message in CSV files under **`data/`**.
- **Fans out** work: one **OPEN** becomes one queued job per **active** registered follower; **MODIFY** / **CLOSE** use a **ticket map** (master ticket ↔ follower ticket) after a successful **OPEN**.
- **Serves a web UI** (dashboard, filtered tables, per–master-ticket lifecycle view) so you can monitor the copier without opening spreadsheets.

**Stack:** [Flask](https://flask.palletsprojects.com/), **no database**, **no WebSockets**, **no Redis** — persistence is **CSV** only. **Authentication is not implemented**; run on **localhost** or a trusted LAN.

**Not in this repo:** MQL5 source for master/client EAs, live risk engine, or order placement on the server (execution stays in MT5 on each machine).

### End-to-end flow

```
Master trade in MT5
  → Master EA POST /trade-event
  → Server appends trades_master.csv + rows in action_queue.csv (PENDING)
  → Follower EA GET /client-actions/<login>  (oldest PENDING; sent_at_utc set once)
  → Follower EA opens/modifies/closes in MT5
  → Follower EA POST /client-actions/confirm
  → Server sets SUCCESS/FAILED, ticket_map on OPEN success, action_log.csv
  → Refresh /dashboard or open /master-ticket/<ticket> for detail
```

## What you get

| Area | Behavior |
|------|----------|
| **Master ingest** | `POST /trade-event` logs every event and enqueues **OPEN** / **MODIFY** / **CLOSE**. |
| **Follower registry** | `clients.csv` + UI/JSON: register, activate/deactivate, edit **symbol_suffix** and **lot_multiplier**. |
| **Queue** | `action_queue.csv`: one row per broadcast; **PENDING** → **SUCCESS** / **FAILED** after confirm. |
| **Ticket map** | After **OPEN** + **SUCCESS**, **master_ticket ↔ client_ticket** is stored for **MODIFY** / **CLOSE**. |
| **Duplicate protection** | **OPEN:** no second OPEN per **(master_ticket, client)** while **PENDING** or **SUCCESS** (retry after **FAILED**). **MODIFY:** skip if same **PENDING** MODIFY for same master, client, **client_ticket**, **SL**, **TP**. **CLOSE:** at most one **PENDING** or **SUCCESS** CLOSE per mapping (retry after **FAILED**). |
| **Web UI** | Dark theme, responsive tables with sticky headers, status badges, dashboard + management pages (see below). |
| **Master trades UI** | Friendly action labels (**Buy** / **Sell**, **Buy close** / **Sell close**, **Buy modify** / **Sell modify**) from `position_type`; CSV keeps **OPEN** / **CLOSE** / **MODIFY**. |
| **Clear data** | Dashboard **Clear log CSVs** → **`POST /data/clear-logs`** resets log CSVs; **`clients.csv` is kept**. |

## Project layout

```text
TradeTwinCopierMT5/
  app.py              # Flask routes
  models.py           # CSV column names + helpers
  storage.py          # CSV I/O, IDs, threading lock
  services.py         # Copier rules, dedupe, stats, filters, detail builders
  templates/          # Jinja: base, dashboard, trades, actions, mappings, clients, master_ticket, _macros.html
  static/style.css
  data/               # Live CSVs (auto-created on first run)
  sample_data/        # Optional: copy into data/ for testing
  requirements.txt
  README.md
```

## Quick start

```powershell
cd "D:\Desktop\Youtube Videos And Projects\Product\TradeTwinCopierMT5"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

- **Dashboard:** [http://127.0.0.1:8000/dashboard](http://127.0.0.1:8000/dashboard) — **`/`** redirects here  
- **Health:** `GET /health` → `{ "success": true, "message": "server is running" }`

**Default bind:** `0.0.0.0:8000`. **`debug=True`** in `app.py` is for **local development**; use a production WSGI server before exposing the app publicly.

**Terminal logging:** HTTP requests, master payloads (readable block), broadcast engine summaries, client poll/confirm, and mapping updates.

## Sample data

Under **`sample_data/`** there is a minimal scenario (1 master OPEN, 3 followers with different outcomes). Copy into `data/`:

```powershell
Copy-Item sample_data\*.csv data\ -Force
```

Details: `sample_data/README.txt`.

## HTTP API reference

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Redirect to `/dashboard` |
| `GET` | `/dashboard` | HTML dashboard |
| `POST` | `/data/clear-logs` | Wipes `trades_master`, `action_queue`, `ticket_map`, `action_log`; **keeps** `clients.csv` |
| `GET` | `/health` | JSON alive check |
| `POST` | `/trade-event` | Master EA: trade event JSON |
| `GET` | `/client-actions/<login>` | Follower EA: oldest **PENDING** action; sets `sent_at_utc` once |
| `POST` | `/client-actions/confirm` | Follower EA: **SUCCESS** / **FAILED** + ticket + message |
| `GET` | `/clients.json` | All registered clients (JSON) |
| `POST` | `/clients/register` | Form or JSON: register follower (optional **`is_active`**) |
| `POST` | `/clients/toggle` | Form or JSON: activate / deactivate |
| `POST` | `/clients/update` | Form or JSON: update **`symbol_suffix`**, **`lot_multiplier`** |
| `GET` | `/trades.json` | Master events as JSON (debug) |

**HTML pages:** `/trades`, `/actions`, `/mappings`, `/clients`, `/master-ticket/<master_ticket>` (path allows numeric or string tickets).

## Web UI

Top navigation: **Dashboard**, **Clients**, **Trades**, **Actions**, **Mappings**.

| Route | What you see |
|-------|----------------|
| **`/dashboard`** | Summary cards: total/active clients, master event count, pending/success/failed actions, **total mapped trades** (ticket map rows), plus secondary cards (queue row count, **open mapped**). Last **10** master events and last **10** queue rows with links. **Clear log CSVs** button. |
| **`/clients`** | Add client (login, name, suffix, lot ×, **active** checkbox). Table: activate/deactivate; per-row **Save changes** for suffix and lot (`POST /clients/update`). |
| **`/trades`** | Master events, newest first. **Filters:** symbol (substring), event type (**OPEN** / **MODIFY** / **CLOSE**), exact master ticket, free-text search. **Queue summary** column: P/S/F counts for that ticket’s actions. Ticket links to detail page. |
| **`/actions`** | Full queue table (ids, times, client, master ticket, type, symbol, position, volume, SL/TP, client ticket, status, sent/confirmed, message). **Filters:** status, client account, action type. Color badges: pending (yellow), success (green), failed (red). Master ticket links to detail. |
| **`/mappings`** | Master ticket, client account, client ticket, symbol, created time. |
| **`/master-ticket/<ticket>`** | **A.** Master event history (chronological). **B.** All broadcasted actions for that ticket. **C.** Per-client summary (mapped ticket, placement state, latest action status, pending/success/fail counts, last action). Plus ticket map rows. |

Tables use horizontal scroll and **sticky** header rows where helpful. Styling: `static/style.css` (dark theme).

## Master EA — `POST /trade-event`

Example JSON:

```json
{
  "event": "OPEN",
  "account_login": 279302258,
  "account_name": "Master Account",
  "server": "Broker-Server",
  "ticket": 1876187145,
  "symbol": "BTCUSD",
  "position_type": "BUY",
  "volume": 0.01,
  "open_price": 66189.72,
  "sl": 0.0,
  "tp": 0.0,
  "magic": 0,
  "comment": ""
}
```

**Event values:** **`OPEN`**, **`MODIFY`**, **`CLOSE`** (normalized case-insensitively). Unknown values are logged but do not enqueue copier actions.

**Rules:**

- **OPEN** — one **PENDING** row per **active** client. Skip duplicate OPEN per **(master_ticket, client)** while **PENDING** or **SUCCESS**; allow retry after **FAILED**.
- **MODIFY** — only clients in **`ticket_map.csv`** for that **`master_ticket`** who are still **active**; includes mapped **`client_ticket`**. Dedupe: skip if identical **PENDING** MODIFY (same SL, TP, client ticket).
- **CLOSE** — same routing as MODIFY; dedupe: skip if a **CLOSE** for that mapping is already **PENDING** or **SUCCESS** (retry after **FAILED**).
- **Per client:** **`symbol_suffix`** appended to master symbol; **`lot_multiplier`** scales volume.

**Typical JSON response:**

```json
{
  "success": true,
  "message": "trade event received",
  "event": "OPEN",
  "ticket": "1876187145",
  "event_id": "E00001",
  "normalized_event": "OPEN",
  "actions_queued": 3
}
```

Invalid JSON → **400** with `{ "success": false, "message": "..." }`.

## Dashboard metrics (explained)

| Metric | Meaning |
|--------|---------|
| **Total clients** / **Active clients** | Rows in `clients.csv`; **active** = receives **OPEN** broadcasts. |
| **Master trade events** | Rows in `trades_master.csv`. |
| **Pending / Successful / Failed actions** | Queue row counts by **status**. |
| **Total mapped trades** | Rows in `ticket_map.csv` (all mappings recorded). |
| **Open mapped** | Map rows whose **(master_ticket, client)** has no **SUCCESS** **CLOSE** in the queue yet. |
| **Queue rows** | Total rows in `action_queue.csv` (all types). |

## Client-mode EA — HTTP polling

Followers are **not** pushed updates. Poll every **1–5 seconds** (e.g. `OnTimer` + `WebRequest`).

### 1) Poll — `GET /client-actions/<client_account_login>`

- Example: `http://127.0.0.1:8000/client-actions/1000001`
- Returns the **oldest PENDING** action for that login.
- First delivery sets **`sent_at_utc`** once; status stays **PENDING** until confirm.

**Empty queue:**

```json
{ "success": true, "action": null }
```

**With work:** `{ "success": true, "action": { ... } }` (fields include `action_id`, `action_type`, `master_ticket`, `symbol`, `position_type`, `volume`, `open_price`, `sl`, `tp`, `magic`, `comment`, `client_ticket`).

Poll → if `action` is `null`, stop → else execute in MT5 → **POST** confirm.

### 2) Confirm — `POST /client-actions/confirm`

- `Content-Type: application/json`
- **`status`:** **`SUCCESS`** or **`FAILED`** only.

On **SUCCESS**, if **`client_ticket`** is omitted or zero, the server keeps the queue row’s existing **`client_ticket`** when updating (important for **MODIFY** / **CLOSE**). For **OPEN** success, supply the follower ticket when possible so **`ticket_map.csv`** can be written.

Success example:

```json
{
  "action_id": "A00001",
  "client_account_login": 1000001,
  "status": "SUCCESS",
  "client_ticket": 987654321,
  "message": "Order placed successfully"
}
```

Failure example:

```json
{
  "action_id": "A00001",
  "client_account_login": 1000001,
  "status": "FAILED",
  "client_ticket": 0,
  "message": "Market closed"
}
```

On **OPEN** + **SUCCESS**, a **`ticket_map.csv`** row is added if that master+client pair is not already mapped. Each confirm appends **`action_log.csv`**.

### Client registry (JSON examples)

**Register** (`POST /clients/register`):

```json
{
  "client_account_login": "1000001",
  "client_name": "Follower 1",
  "symbol_suffix": ".m",
  "lot_multiplier": "1",
  "is_active": true
}
```

**Update settings** (`POST /clients/update`):

```json
{
  "client_account_login": "1000001",
  "symbol_suffix": ".m",
  "lot_multiplier": "0.5"
}
```

## CSV files (`data/`)

| File | Role |
|------|------|
| `trades_master.csv` | Append-only master payloads |
| `clients.csv` | Follower accounts: login, name, **is_active**, **symbol_suffix**, **lot_multiplier** |
| `action_queue.csv` | Jobs: **action_id**, **created_at_utc**, **master_ticket**, **master_event**, client, **action_type**, symbol, side, volume, open/sl/tp, magic, comment, **status**, **sent_at_utc**, **confirmed_at_utc**, **client_ticket**, **message** |
| `ticket_map.csv` | Successful **OPEN**: master ↔ follower ticket (+ symbol, position_type, created_at) |
| `action_log.csv` | Confirm audit trail |

Files get **headers** if missing. Reads/writes use a **lock** for light concurrency.

## MT5 `WebRequest`

**Tools → Options → Expert Advisors →** allow your base URL (e.g. `http://127.0.0.1:8000`). Use **`POST`** with JSON and **`Content-Type: application/json`** where required.

## Security

v1 has **no authentication**. Use **localhost** or a **private network** unless you add a reverse proxy and auth.

## Requirements

- Python **3.9+**
- **Flask 3.x** — see `requirements.txt`

## Disclaimer

Use at your own risk. Follow your broker’s terms and applicable regulations.
