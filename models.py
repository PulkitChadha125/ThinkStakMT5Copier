"""
Column names and small helpers for CSV rows (TradeTwin copier v1).

Keeping field names in one place avoids typos across storage and services.
"""

from typing import Any, Dict, List

# --- trades_master.csv ---
TRADES_MASTER_FIELDS: List[str] = [
    "event_id",
    "received_at_utc",
    "event",
    "master_account_login",
    "master_account_name",
    "master_server",
    "master_ticket",
    "symbol",
    "position_type",
    "volume",
    "open_price",
    "sl",
    "tp",
    "magic",
    "comment",
]

# --- clients.csv ---
CLIENTS_FIELDS: List[str] = [
    "client_account_login",
    "client_name",
    "is_active",
    "symbol_suffix",
    "lot_multiplier",
]

# --- action_queue.csv ---
# Core columns per spec: action_id, master_ticket, client_account_login, action_type,
# symbol, position_type, volume, sl, tp, open_price, client_ticket, status,
# sent_at_utc, confirmed_at_utc. Extra: created_at_utc, master_event, magic, comment, message.
ACTION_QUEUE_FIELDS: List[str] = [
    "action_id",
    "created_at_utc",
    "master_ticket",
    "master_event",
    "client_account_login",
    "action_type",
    "symbol",
    "position_type",
    "volume",
    "open_price",
    "sl",
    "tp",
    "magic",
    "comment",
    "status",
    "sent_at_utc",
    "confirmed_at_utc",
    "client_ticket",
    "message",
]

# --- ticket_map.csv ---
TICKET_MAP_FIELDS: List[str] = [
    "master_ticket",
    "client_account_login",
    "client_ticket",
    "symbol",
    "position_type",
    "created_at_utc",
]

# --- action_log.csv ---
ACTION_LOG_FIELDS: List[str] = [
    "log_id",
    "timestamp_utc",
    "action_id",
    "client_account_login",
    "status",
    "message",
]

# Status values for action_queue rows
STATUS_PENDING = "PENDING"
STATUS_SUCCESS = "SUCCESS"
STATUS_FAILED = "FAILED"

VALID_MASTER_EVENTS = frozenset({"OPEN", "MODIFY", "CLOSE"})


def normalize_master_event(raw: Any) -> str:
    """Turn EA payload into OPEN / MODIFY / CLOSE, or empty string if unknown."""
    if raw is None:
        return ""
    s = str(raw).strip().upper()
    # Some EAs send numeric codes; extend here if you document them.
    if s in VALID_MASTER_EVENTS:
        return s
    return ""


def row_to_strings(row: Dict[str, Any], fieldnames: List[str]) -> Dict[str, str]:
    """CSV stores strings only; None becomes empty."""
    out: Dict[str, str] = {}
    for k in fieldnames:
        v = row.get(k)
        if v is None:
            out[k] = ""
        else:
            out[k] = str(v)
    return out
