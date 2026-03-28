# TradeTwin — MT5 trade copier backend (v1, CSV)

Flask service for a **master → followers** trade copier: the **master EA** sends events over HTTP, the server **broadcasts** work to registered **client accounts** via CSV files, and **follower EAs** **poll** for jobs and **confirm** results. No WebSockets, no database — only the **csv** module and plain HTTP.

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

## Project layout

```text
TradeTwinCopierMT5/
  app.py              # Flask routes, logging
  models.py           # CSV column names + helpers
  storage.py          # CSV I/O, IDs, threading lock
  services.py         # Copier rules, dedupe, stats, detail builders
  templates/          # Jinja HTML (dashboard, trades, actions, mappings, clients, master_ticket)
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
| `/trades` | Master events, newest first; **Action** column shows human labels (**Buy** / **Sell** for opens, **Buy close** / **Sell close** for closes) from `position_type`; CSV still stores `OPEN` / `CLOSE`. |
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
