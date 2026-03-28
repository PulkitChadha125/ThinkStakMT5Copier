"""
CSV file access for TradeTwin copier v1.

All reads/writes go through a lock so simple concurrent requests do not corrupt files.
Files under data/ are created automatically with headers when missing.
"""

from __future__ import annotations

import csv
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from models import (
    ACTION_LOG_FIELDS,
    ACTION_QUEUE_FIELDS,
    CLIENTS_FIELDS,
    TICKET_MAP_FIELDS,
    TRADES_MASTER_FIELDS,
)

# Project root (folder containing app.py)
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

# Reentrant lock: one service call can perform several storage operations atomically.
_csv_lock = threading.RLock()

TRADES_MASTER_CSV = DATA_DIR / "trades_master.csv"
CLIENTS_CSV = DATA_DIR / "clients.csv"
ACTION_QUEUE_CSV = DATA_DIR / "action_queue.csv"
TICKET_MAP_CSV = DATA_DIR / "ticket_map.csv"
ACTION_LOG_CSV = DATA_DIR / "action_log.csv"


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _write_header_only(path: Path, fieldnames: List[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()


def init_csv_files_if_missing() -> None:
    """Create empty CSVs with correct headers if they do not exist."""
    with _csv_lock:
        ensure_data_dir()
        _init_files_nolock()


def _load_csv(path: Path, fieldnames: List[str]) -> List[Dict[str, str]]:
    """Read CSV; caller must hold _csv_lock."""
    if not path.exists() or path.stat().st_size == 0:
        return []
    rows: List[Dict[str, str]] = []
    try:
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for raw in reader:
                if raw is None:
                    continue
                row = {k: (raw.get(k) or "").strip() for k in fieldnames}
                rows.append(row)
    except Exception:
        return []
    return rows


def _save_csv(path: Path, fieldnames: List[str], rows: List[Dict[str, str]]) -> None:
    """Overwrite CSV; caller must hold _csv_lock."""
    ensure_data_dir()
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


def read_csv_safe(path: Path, fieldnames: List[str]) -> List[Dict[str, str]]:
    """
    Read entire CSV into a list of dicts. Returns [] if missing, empty, or unreadable.
    Unknown columns are ignored; missing keys become "".
    """
    with _csv_lock:
        ensure_data_dir()
        _init_files_nolock()
        return _load_csv(path, fieldnames)


def _init_files_nolock() -> None:
    """Ensure headers exist; caller must hold _csv_lock."""
    mapping: List[Tuple[Path, List[str]]] = [
        (TRADES_MASTER_CSV, TRADES_MASTER_FIELDS),
        (CLIENTS_CSV, CLIENTS_FIELDS),
        (ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS),
        (TICKET_MAP_CSV, TICKET_MAP_FIELDS),
        (ACTION_LOG_CSV, ACTION_LOG_FIELDS),
    ]
    for path, fields in mapping:
        if not path.exists():
            _write_header_only(path, fields)


def write_csv_all_rows(path: Path, fieldnames: List[str], rows: List[Dict[str, str]]) -> None:
    """Replace CSV contents (used after row updates)."""
    with _csv_lock:
        ensure_data_dir()
        _save_csv(path, fieldnames, rows)


def append_csv_row(path: Path, fieldnames: List[str], row: Dict[str, Any]) -> None:
    """Append one row; creates file with header if needed."""
    with _csv_lock:
        ensure_data_dir()
        _init_files_nolock()
        str_row = {k: "" if row.get(k) is None else str(row[k]) for k in fieldnames}
        file_exists = path.exists() and path.stat().st_size > 0
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            if not file_exists:
                w.writeheader()
            w.writerow(str_row)


def with_csv_lock(fn: Callable[[], Any]) -> Any:
    with _csv_lock:
        return fn()


# --- ID helpers (scan existing rows) ---

_ID_RE = re.compile(r"^([A-Z]+)(\d+)$")


def _max_numeric_suffix(ids: List[str], prefix: str) -> int:
    m = 0
    p = prefix.upper()
    for i in ids:
        match = _ID_RE.match(i.strip().upper())
        if match and match.group(1) == p:
            m = max(m, int(match.group(2)))
    return m


def generate_event_id() -> str:
    rows = read_csv_safe(TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
    n = _max_numeric_suffix([r["event_id"] for r in rows], "E") + 1
    return f"E{n:05d}"


def generate_action_id() -> str:
    rows = read_csv_safe(ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    n = _max_numeric_suffix([r["action_id"] for r in rows], "A") + 1
    return f"A{n:05d}"


def generate_log_id() -> str:
    rows = read_csv_safe(ACTION_LOG_CSV, ACTION_LOG_FIELDS)
    n = _max_numeric_suffix([r["log_id"] for r in rows], "L") + 1
    return f"L{n:05d}"


def utc_now_string() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def append_action_log(
    action_id: str,
    client_account_login: str,
    status: str,
    message: str,
) -> None:
    row = {
        "log_id": generate_log_id(),
        "timestamp_utc": utc_now_string(),
        "action_id": action_id,
        "client_account_login": client_account_login,
        "status": status,
        "message": message[:2000] if message else "",
    }
    append_csv_row(ACTION_LOG_CSV, ACTION_LOG_FIELDS, row)


def update_action_status(
    action_id: str,
    client_account_login: str,
    *,
    status: str,
    client_ticket: str = "",
    message: str = "",
    set_confirmed_now: bool = True,
) -> bool:
    """
    Update one action row matching action_id and client_account_login.
    Returns True if a row was updated.
    """
    with _csv_lock:
        ensure_data_dir()
        _init_files_nolock()
        rows = _load_csv(ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
        login_norm = str(client_account_login).strip()
        updated = False
        for r in rows:
            if r["action_id"] == action_id and r["client_account_login"] == login_norm:
                r["status"] = status
                r["client_ticket"] = client_ticket or r.get("client_ticket", "")
                r["message"] = message[:2000] if message else ""
                if set_confirmed_now and status in ("SUCCESS", "FAILED"):
                    r["confirmed_at_utc"] = utc_now_string()
                updated = True
                break
        if updated:
            _save_csv(ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS, rows)
        return updated


def update_action_sent_at(action_id: str, client_account_login: str) -> bool:
    """Set sent_at_utc once when client polls (if still empty)."""
    with _csv_lock:
        ensure_data_dir()
        _init_files_nolock()
        rows = _load_csv(ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
        login_norm = str(client_account_login).strip()
        changed = False
        for r in rows:
            if r["action_id"] == action_id and r["client_account_login"] == login_norm:
                if not r.get("sent_at_utc"):
                    r["sent_at_utc"] = utc_now_string()
                    changed = True
                break
        if changed:
            _save_csv(ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS, rows)
        return changed


def append_ticket_map_row(
    master_ticket: str,
    client_account_login: str,
    client_ticket: str,
    symbol: str,
    position_type: str,
) -> None:
    row = {
        "master_ticket": master_ticket,
        "client_account_login": str(client_account_login).strip(),
        "client_ticket": str(client_ticket).strip(),
        "symbol": symbol,
        "position_type": position_type,
        "created_at_utc": utc_now_string(),
    }
    append_csv_row(TICKET_MAP_CSV, TICKET_MAP_FIELDS, row)


def ticket_map_exists(master_ticket: str, client_login: str) -> bool:
    mt = str(master_ticket).strip()
    cl = str(client_login).strip()
    for r in read_csv_safe(TICKET_MAP_CSV, TICKET_MAP_FIELDS):
        if r["master_ticket"] == mt and r["client_account_login"] == cl:
            return True
    return False


def clear_log_csv_files() -> None:
    """
    Wipe log / queue / map data: reset these CSVs to headers only.

    Does NOT delete clients.csv (follower registry is kept).
    """
    with _csv_lock:
        ensure_data_dir()
        _save_csv(TRADES_MASTER_CSV, TRADES_MASTER_FIELDS, [])
        _save_csv(ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS, [])
        _save_csv(TICKET_MAP_CSV, TICKET_MAP_FIELDS, [])
        _save_csv(ACTION_LOG_CSV, ACTION_LOG_FIELDS, [])
