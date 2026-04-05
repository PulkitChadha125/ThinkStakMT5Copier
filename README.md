# TradeTwin — MT5 trade copier backend (v1, CSV)

## What this project does

**TradeTwin** is the **middle layer** between a **master** MetaTrader 5 account and one or more **follower** MT5 accounts. This repository is **only the Python server** — not the Expert Advisors. You (or your team) run **two kinds of EAs** in MT5:

1. **Master-mode EA** — when the master opens, modifies, or closes a trade, it sends a JSON payload to this server with **`POST /trade-event`**.
2. **Client-mode EA** — each follower account periodically calls **`GET /client-actions/<its_account_login>`**. If work is waiting, the EA executes the same kind of action on the follower account, then reports **`POST /client-actions/confirm`** (**SUCCESS** or **FAILED** + follower ticket).

The server:

- **Records** every master message in CSV files under **`data/`**.
- **Fans out** work: one **OPEN** becomes one queued job per **active** registered follower; **MODIFY** / **CLOSE** use a **ticket map** (master ticket ↔ follower ticket) built after a successful **OPEN**.
- **Serves a small website** (dashboard, tables, per–master-ticket detail) so you can see broadcasts, pending/success/failed jobs, and mappings without opening Excel.

**Stack:** [Flask](https://flask.palletsprojects.com/), **no database**, **no WebSockets**, **no Redis** — persistence is **CSV** only (good for v1 and local demos). **Authentication is not implemented**; run on **localhost** or a trusted LAN.

**What this repo does *not* include:** MQL5 source for master/client EAs, live risk engine, or placement of orders on the server (all execution stays inside MT5 on each machine).

### End-to-end flow (one line per step)

```
Master trade happens in MT5
    → Master EA POST /trade-event
    → Server appends trades_master.csv + creates rows in action_queue.csv (PENDING)
    → Follower EA GET /client-actions/<login>  (oldest job; sent_at_utc set once)
    → Follower EA opens/modifies/closes in MT5
    → Follower EA POST /client-actions/confirm
    → Server sets SUCCESS/FAILED, writes ticket_map on OPEN success, logs to action_log.csv
    → You refresh /dashboard or /trades to see state
```

## What you get

| Area | Behavior |
|------|------------|
| **Master ingest** | `POST /trade-event` logs every event and enqueues copier actions (**OPEN** / **MODIFY** / **CLOSE**). |
| **Follower registry** | `clients.csv` + web UI and JSON APIs to register, list, and activate/deactivate accounts. |
| **Queue** | `action_queue.csv` stores one row per broadcast; statuses **PENDING** → **SUCCESS** / **FAILED** after the client confirms. |
| **Ticket map** | After **OPEN** + **SUCCESS**, **master_ticket ↔ client_ticket** is stored for **MODIFY** / **CLOSE** routing. |
| **Duplicate protection** | No duplicate **OPEN** per **(master_ticket, client)** while **PENDING** or **SUCCESS**; no duplicate **identical** **PENDING** **MODIFY**/**CLOSE** (same params + mapped ticket). |
| **Dashboard** | Metrics: total broadcasts, successful/failed placements, open mapped trades, clients, pending queue depth. |
| **Master ticket page** | Per-ticket view: latest master event, follower table (placement outcome, client ticket, pending/success/fail counts), full action list, history, map. |
| **UI** | Dark theme, readable **data tables**, status **pills**, responsive **table** scrolling. |
| **Master trades display** | **Action** column uses friendly labels (**Buy** / **Sell**, **Buy close** / **Sell close**, **Buy modify** / **Sell modify**) from `OPEN`/`CLOSE`/`MODIFY` + `position_type`; stored CSV values stay standard. |
| **Clear data** | Dashboard **Delete all logs** → **`POST /data/clear-logs`** resets log CSVs; **`clients.csv` is kept**. |

## Project layout

```text
TradeTwinCopierMT5/
  app.py              # Flask routes, logging
  models.py           # CSV column names + helpers
  storage.py          # CSV I/O, IDs, threading lock
  services.py         # Copier rules, dedupe, stats, detail builders
  templates/          # Jinja: base, dashboard, trades, actions, mappings, clients, master_ticket, _macros.html
  static/style.css
  data/               # Live CSVs (auto-created on first run)
  sample_data/        # Ready-made CSVs — copy into data/ for testing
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

- **Dashboard:** [http://127.0.0.1:8000/dashboard](http://127.0.0.1:8000/dashboard) — `/` redirects here  
- **Health:** `GET /health` → `{ "success": true, "message": "server is running" }`

**Default bind:** `0.0.0.0:8000` (reachable from other PCs on the LAN if the firewall allows it). **`debug=True`** in `app.py` is for **local development** (auto-reload); turn it off or use a production WSGI server before exposing the app publicly.

**Terminal logging:** Each HTTP request is logged (method, path, client IP). Master payloads are logged in a readable block (missing optional fields are warned but still accepted).

## Sample data (realistic test set)

Under **`sample_data/`** there is a **minimal story**:

- **1 master** account, **1 OPEN** on **BTCUSD** (ticket `1876187145`).
- **3 follower** accounts, each with one **OPEN** action.
- **1000001** — **SUCCESS** + **ticket_map** row (client ticket `4521987634`).
- **1000002** — **PENDING** (polled, `sent_at_utc` set, not confirmed).
- **1000003** — **FAILED** (“Not enough money”).

Load it (overwrites `data/*.csv`):

```powershell
Copy-Item sample_data\*.csv data\ -Force
```

More detail: `sample_data/README.txt`.

## HTTP API reference

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Redirect to `/dashboard` |
| `GET` | `/dashboard` | HTML summary (includes **Delete all logs** button) |
| `POST` | `/data/clear-logs` | Wipes `trades_master`, `action_queue`, `ticket_map`, `action_log`; **does not** remove `clients.csv` → redirect to dashboard |
| `GET` | `/health` | JSON alive check |
| `POST` | `/trade-event` | Master EA: send trade event JSON |
| `GET` | `/client-actions/<login>` | Follower EA: oldest **PENDING** action (sets `sent_at_utc` once) |
| `POST` | `/client-actions/confirm` | Follower EA: **SUCCESS** / **FAILED** + ticket + message |
| `GET` | `/clients.json` | All registered clients (JSON) |
| `POST` | `/clients/register` | Form or JSON: register follower |
| `POST` | `/clients/toggle` | Form or JSON: activate / deactivate |
| `GET` | `/trades.json` | Master events as JSON (debug) |

HTML pages: `/trades`, `/actions`, `/mappings`, `/clients`, `/master-ticket/<master_ticket>`.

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

**Event values:** **`OPEN`**, **`MODIFY`**, **`CLOSE`** (case-insensitive). Unknown values are logged to `trades_master.csv` but do not enqueue copier actions.

**Rules:**

- **`OPEN`** — one **PENDING** row per **active** client (`is_active` in `clients.csv`). **Duplicate protection:** skip if that client already has an **OPEN** for the same **`master_ticket`** in **PENDING** or **SUCCESS** (a failed **OPEN** can be retried when the master sends again).
- **`MODIFY` / `CLOSE`** — only for clients present in **`ticket_map.csv`** for that **`master_ticket`**; each row carries the mapped **`client_ticket`**. **Duplicate protection:** skip if an **identical** **PENDING** row already exists (same client, type, mapped ticket, and same symbol / volume / open / SL / TP / side).
- **Per client:** **`symbol_suffix`** is appended to the master symbol; **`lot_multiplier`** scales volume.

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
| **Total broadcasts** | Rows in `action_queue.csv` (one row = one job sent to one follower). |
| **Successful / failed placements** | Actions in **SUCCESS** or **FAILED** (set only via **`POST /client-actions/confirm`**). |
| **Open mapped trades** | Rows in `ticket_map.csv` where the pair **(master_ticket, client_account_login)** has **no** **CLOSE** with **SUCCESS** in the action queue yet. |
| **Pending actions** | Rows still **PENDING** (waiting for follower confirm). |
| **Clients / master events** | Registry size and count of rows in `trades_master.csv`. |

## Web UI routes

| URL | What you see |
|-----|----------------|
| `/dashboard` | Metric cards (copier activity + accounts). |
| `/trades` | Master events, newest first; **Action** column shows human labels (**Buy** / **Sell**, **Buy close** / **Sell close**, **Buy modify** / **Sell modify**) from `position_type`; CSV still stores `OPEN` / `CLOSE` / `MODIFY`. |
| `/actions?status=pending` | Queue with filters: all, pending, success, failed. |
| `/mappings` | Master ↔ follower ticket map. |
| `/clients` | Register / toggle followers. |
| `/master-ticket/<ticket>` | **Latest master event** for that ticket, **follower summary** (who placed, ticket, pending/success/fail counts), **all actions**, **event history**, **map**. |

Tables use shared styling (`data-table`, status pills, horizontal scroll on small screens).

## Client-mode EA (follower) — HTTP polling

Followers are **not** pushed updates. Use an **OnTimer** (or similar) every **1–5 seconds** and `WebRequest`.

### 1) Poll — `GET /client-actions/<client_account_login>`

- Example: `http://127.0.0.1:8000/client-actions/1000001`
- Returns the **oldest PENDING** action for that login.
- First delivery sets **`sent_at_utc`** once; status stays **PENDING** until confirm.
- Empty queue:

```json
{ "success": true, "action": null, "message": "no pending action" }
```

**Loop:** poll → if `action` is `null`, exit → else execute in MT5 → **POST** confirm.

### 2) Confirm — `POST /client-actions/confirm`

- `Content-Type: application/json`
- **`status`:** only **`SUCCESS`** or **`FAILED`**.

Success:

```json
{
  "action_id": "A00001",
  "client_account_login": 1000001,
  "status": "SUCCESS",
  "client_ticket": 987654321,
  "message": "Order placed successfully"
}
```

Failure:

```json
{
  "action_id": "A00001",
  "client_account_login": 1000001,
  "status": "FAILED",
  "client_ticket": 0,
  "message": "Market closed"
}
```

On **OPEN** + **SUCCESS**, **`ticket_map.csv`** gets a row if that master+client pair is not already mapped. A row also goes to **`action_log.csv`**.

## CSV files (under `data/`)

| File | Role |
|------|------|
| `trades_master.csv` | Append-only log of every master payload |
| `clients.csv` | Follower accounts, active flag, suffix, lot multiplier |
| `action_queue.csv` | Broadcast jobs + `sent_at_utc` / `confirmed_at_utc` / status |
| `ticket_map.csv` | Successful **OPEN**: master ticket → follower ticket |
| `action_log.csv` | Optional audit trail on each confirm |

Files are **created with headers** if missing. Access is **serialized** with a lock to reduce corruption under light concurrency.

## MT5 `WebRequest`

**Tools → Options → Expert Advisors →** allow your base URL (e.g. `http://127.0.0.1:8000`). Use **`POST`** with a JSON body and **`Content-Type: application/json`** where required.

## Security

v1 has **no authentication**. Use **localhost** or a **private network** only unless you add a reverse proxy and auth later.

## Requirements

- Python **3.9+**
- **Flask 3.x** — see `requirements.txt`

## Disclaimer

Use at your own risk. Follow your broker’s terms and applicable regulations.
