"""
Business logic: master events, client polling, confirmations, dashboard stats.

Kept plain functions for a beginner-friendly codebase.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

import storage
from models import (
    ACTION_QUEUE_FIELDS,
    CLIENTS_FIELDS,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SUCCESS,
    TICKET_MAP_FIELDS,
    TRADES_MASTER_FIELDS,
    normalize_master_event,
    row_to_strings,
)

logger = logging.getLogger(__name__)


def get_client_ip_from_request(request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def parse_json_body(request) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]:
    raw = request.get_data(as_text=True)
    if raw is None or not raw.strip():
        return None, raw or "", "Request body is empty"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, raw, f"Invalid JSON: {exc}"
    if not isinstance(data, dict):
        return None, raw, "JSON must be an object at the root (not a list or string)"
    return data, raw, None


# --- clients ---


def _truthy_active(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes", "active")


def get_all_clients() -> List[Dict[str, str]]:
    return storage.read_csv_safe(storage.CLIENTS_CSV, CLIENTS_FIELDS)


def get_active_clients() -> List[Dict[str, str]]:
    return [r for r in get_all_clients() if _truthy_active(r.get("is_active", ""))]


def is_follower_active(client_account_login: str) -> bool:
    """True if client exists in clients.csv and is_active."""
    login = str(client_account_login).strip()
    for r in get_all_clients():
        if r["client_account_login"] == login:
            return _truthy_active(r.get("is_active", ""))
    return False


def register_client(
    client_account_login: str,
    client_name: str,
    symbol_suffix: str = "",
    lot_multiplier: str = "1",
    is_active: bool = True,
) -> Tuple[bool, str]:
    def _run() -> Tuple[bool, str]:
        login = str(client_account_login).strip()
        if not login:
            return False, "client_account_login is required"
        name = (client_name or "").strip() or login
        try:
            float(lot_multiplier or "1")
        except ValueError:
            return False, "lot_multiplier must be a number"
        for r in get_all_clients():
            if r["client_account_login"] == login:
                return False, "client already registered"
        row = {
            "client_account_login": login,
            "client_name": name,
            "is_active": "1" if is_active else "0",
            "symbol_suffix": symbol_suffix or "",
            "lot_multiplier": str(lot_multiplier or "1"),
        }
        storage.append_csv_row(storage.CLIENTS_CSV, CLIENTS_FIELDS, row)
        logger.info("Client registered | login=%s name=%s active=%s", login, name, row["is_active"])
        return True, "registered"

    return storage.with_csv_lock(_run)


def update_client_settings(
    client_account_login: str,
    symbol_suffix: str,
    lot_multiplier: str,
) -> Tuple[bool, str]:
    """Update symbol_suffix and lot_multiplier for a registered client."""

    def _run() -> Tuple[bool, str]:
        login = str(client_account_login).strip()
        if not login:
            return False, "client_account_login is required"
        try:
            float((lot_multiplier or "1").strip() or "1")
        except ValueError:
            return False, "lot_multiplier must be a number"
        rows = get_all_clients()
        found = False
        for r in rows:
            if r["client_account_login"] == login:
                r["symbol_suffix"] = (symbol_suffix or "").strip()
                r["lot_multiplier"] = str((lot_multiplier or "1").strip() or "1")
                found = True
                break
        if not found:
            return False, "client not found"
        storage.write_csv_all_rows(storage.CLIENTS_CSV, CLIENTS_FIELDS, rows)
        logger.info("Client settings updated | login=%s suffix=%s lot×=%s", login, symbol_suffix, lot_multiplier)
        return True, "updated"

    return storage.with_csv_lock(_run)


def toggle_client(client_account_login: str, is_active: bool) -> Tuple[bool, str]:
    def _run() -> Tuple[bool, str]:
        login = str(client_account_login).strip()
        rows = get_all_clients()
        found = False
        for r in rows:
            if r["client_account_login"] == login:
                r["is_active"] = "1" if is_active else "0"
                found = True
                break
        if not found:
            return False, "client not found"
        storage.write_csv_all_rows(storage.CLIENTS_CSV, CLIENTS_FIELDS, rows)
        logger.info("Client toggled | login=%s active=%s", login, is_active)
        return True, "updated"

    return storage.with_csv_lock(_run)


# --- ticket map ---


def get_ticket_mappings_for_master_ticket(master_ticket: str) -> List[Dict[str, str]]:
    mt = str(master_ticket).strip()
    out: List[Dict[str, str]] = []
    for r in storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS):
        if r["master_ticket"] == mt:
            out.append(dict(r))
    return out


# --- duplicate protection (per client + pending MODIFY/CLOSE dedupe) ---


def client_has_open_pending_or_success(master_ticket: str, client_account_login: str) -> bool:
    """True if this client already has an OPEN for this master ticket in PENDING or SUCCESS."""
    mt = str(master_ticket).strip()
    cl = str(client_account_login).strip()
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        if r["master_ticket"] != mt or r["client_account_login"] != cl:
            continue
        if r["action_type"].strip().upper() != "OPEN":
            continue
        if r["status"] in (STATUS_PENDING, STATUS_SUCCESS):
            return True
    return False


def pending_modify_duplicate_sl_tp(
    master_ticket: str,
    client_account_login: str,
    client_ticket: str,
    sl: Any,
    tp: Any,
) -> bool:
    """
    MODIFY duplicate: same master + client + mapped client_ticket + SL + TP already PENDING.
    """
    mt = str(master_ticket).strip()
    cl = str(client_account_login).strip()
    ctk = str(client_ticket).strip()
    sl_n = str(sl if sl is not None else "").strip()
    tp_n = str(tp if tp is not None else "").strip()
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        if r["status"] != STATUS_PENDING:
            continue
        if r["master_ticket"] != mt or r["client_account_login"] != cl:
            continue
        if r["action_type"].strip().upper() != "MODIFY":
            continue
        if (r.get("client_ticket") or "").strip() != ctk:
            continue
        if (r.get("sl") or "").strip() == sl_n and (r.get("tp") or "").strip() == tp_n:
            return True
    return False


def close_broadcast_blocked_for_mapping(
    master_ticket: str,
    client_account_login: str,
    client_ticket: str,
) -> bool:
    """
    Only one CLOSE per mapping: block if PENDING CLOSE or SUCCESS CLOSE already exists
    for this master_ticket + client + client_ticket. Allow new CLOSE after FAILED.
    """
    mt = str(master_ticket).strip()
    cl = str(client_account_login).strip()
    ctk = str(client_ticket).strip()
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        if r["master_ticket"] != mt or r["client_account_login"] != cl:
            continue
        if r["action_type"].strip().upper() != "CLOSE":
            continue
        if (r.get("client_ticket") or "").strip() != ctk:
            continue
        st = r["status"].strip().upper()
        if st == STATUS_PENDING or st == STATUS_SUCCESS:
            return True
    return False


# --- symbol / volume per client ---


def _client_symbol(master_symbol: str, client_row: Dict[str, str]) -> str:
    base = (master_symbol or "").strip()
    suf = (client_row.get("symbol_suffix") or "").strip()
    if not suf:
        return base
    return f"{base}{suf}"


def _client_volume(master_volume: Any, client_row: Dict[str, str]) -> str:
    try:
        mv = float(master_volume)
    except (TypeError, ValueError):
        mv = 0.0
    try:
        mult = float((client_row.get("lot_multiplier") or "1").strip() or "1")
    except ValueError:
        mult = 1.0
    return str(round(mv * mult, 8))


# --- create actions from master event ---


def _append_action_row(
    *,
    master_ticket: str,
    master_event: str,
    client_login: str,
    action_type: str,
    symbol: str,
    position_type: str,
    volume: str,
    open_price: Any,
    sl: Any,
    tp: Any,
    magic: Any,
    comment: Any,
    client_ticket: str = "",
) -> str:
    aid = storage.generate_action_id()
    row = {
        "action_id": aid,
        "created_at_utc": storage.utc_now_string(),
        "master_ticket": str(master_ticket).strip(),
        "master_event": master_event,
        "client_account_login": str(client_login).strip(),
        "action_type": action_type,
        "symbol": symbol,
        "position_type": str(position_type or ""),
        "volume": volume,
        "open_price": "" if open_price is None else str(open_price),
        "sl": "" if sl is None else str(sl),
        "tp": "" if tp is None else str(tp),
        "magic": "" if magic is None else str(magic),
        "comment": "" if comment is None else str(comment),
        "status": STATUS_PENDING,
        "sent_at_utc": "",
        "confirmed_at_utc": "",
        "client_ticket": client_ticket,
        "message": "",
    }
    storage.append_csv_row(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS, row)
    return aid


def create_open_broadcast(master_payload: Dict[str, Any]) -> List[str]:
    """One OPEN action per active client (skips clients that already have OPEN PENDING/SUCCESS)."""
    mt = str(master_payload.get("ticket", "")).strip()
    ids: List[str] = []
    for c in get_active_clients():
        cl = c["client_account_login"]
        if client_has_open_pending_or_success(mt, cl):
            logger.info(
                "Skip duplicate OPEN | master_ticket=%s client=%s (OPEN already pending or success)",
                mt,
                cl,
            )
            continue
        sym = _client_symbol(str(master_payload.get("symbol", "")), c)
        vol = _client_volume(master_payload.get("volume"), c)
        aid = _append_action_row(
            master_ticket=mt,
            master_event="OPEN",
            client_login=cl,
            action_type="OPEN",
            symbol=sym,
            position_type=master_payload.get("position_type"),
            volume=vol,
            open_price=master_payload.get("open_price"),
            sl=master_payload.get("sl"),
            tp=master_payload.get("tp"),
            magic=master_payload.get("magic"),
            comment=master_payload.get("comment"),
            client_ticket="",
        )
        ids.append(aid)
        logger.info(
            "OPEN queued | id=%s master_ticket=%s client=%s symbol=%s volume=%s",
            aid,
            mt,
            cl,
            sym,
            vol,
        )
    return ids


def create_modify_or_close_actions(
    master_payload: Dict[str, Any],
    action_type: str,
) -> List[str]:
    """
    MODIFY or CLOSE for each ticket_map row for this master_ticket.
    Only active registered followers receive jobs. MODIFY dedupes on SL+TP+client_ticket PENDING.
    CLOSE allows at most one PENDING or one SUCCESS per mapping (retry after FAILED).
    """
    mt = str(master_payload.get("ticket", "")).strip()
    at = action_type.strip().upper()
    if at not in ("MODIFY", "CLOSE"):
        logger.warning("create_modify_or_close_actions | invalid action_type=%r", action_type)
        return []
    mappings = get_ticket_mappings_for_master_ticket(mt)
    if not mappings:
        logger.warning("Broadcast skipped | no ticket_map rows | master_ticket=%s action=%s", mt, at)
        return []
    ids: List[str] = []
    clients = {r["client_account_login"]: r for r in get_all_clients()}
    for m in mappings:
        cl = m["client_account_login"]
        ctk = m["client_ticket"]
        if not is_follower_active(cl):
            logger.info(
                "Broadcast skip | MODIFY/CLOSE not sent to inactive/missing client | master=%s client=%s",
                mt,
                cl,
            )
            continue

        client_row = clients.get(cl, {})
        sym = _client_symbol(str(master_payload.get("symbol", m.get("symbol", ""))), client_row)
        vol = _client_volume(master_payload.get("volume"), client_row)
        pos = master_payload.get("position_type", m.get("position_type", ""))
        sl_v = master_payload.get("sl")
        tp_v = master_payload.get("tp")

        if at == "MODIFY":
            if pending_modify_duplicate_sl_tp(mt, cl, ctk, sl_v, tp_v):
                logger.info(
                    "Skip duplicate MODIFY | master=%s client=%s ticket=%s (same SL/TP already PENDING)",
                    mt,
                    cl,
                    ctk,
                )
                continue
        elif at == "CLOSE":
            if close_broadcast_blocked_for_mapping(mt, cl, ctk):
                logger.info(
                    "Skip CLOSE | master=%s client=%s client_ticket=%s (PENDING or SUCCESS CLOSE exists)",
                    mt,
                    cl,
                    ctk,
                )
                continue

        aid = _append_action_row(
            master_ticket=mt,
            master_event=at,
            client_login=cl,
            action_type=at,
            symbol=sym,
            position_type=pos,
            volume=vol,
            open_price=master_payload.get("open_price"),
            sl=sl_v,
            tp=tp_v,
            magic=master_payload.get("magic"),
            comment=master_payload.get("comment"),
            client_ticket=ctk,
        )
        ids.append(aid)
        logger.info(
            "Action queued | id=%s type=%s master_ticket=%s client=%s client_ticket=%s",
            aid,
            at,
            mt,
            cl,
            ctk,
        )
    return ids


def append_master_trade_row(data: Dict[str, Any], event_id: str) -> None:
    row = row_to_strings(
        {
            "event_id": event_id,
            "received_at_utc": storage.utc_now_string(),
            "event": str(data.get("event", "")),
            "master_account_login": str(data.get("account_login", "")),
            "master_account_name": str(data.get("account_name", "")),
            "master_server": str(data.get("server", "")),
            "master_ticket": str(data.get("ticket", "")),
            "symbol": str(data.get("symbol", "")),
            "position_type": str(data.get("position_type", "")),
            "volume": str(data.get("volume", "")),
            "open_price": str(data.get("open_price", "")),
            "sl": str(data.get("sl", "")),
            "tp": str(data.get("tp", "")),
            "magic": str(data.get("magic", "")),
            "comment": str(data.get("comment", "")),
        },
        TRADES_MASTER_FIELDS,
    )
    storage.append_csv_row(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS, row)


def process_master_trade_event(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Log master row and enqueue copier actions.
    Returns a small summary for API / logging.
    """

    def _run() -> Dict[str, Any]:
        ev = normalize_master_event(data.get("event"))
        event_id = storage.generate_event_id()
        append_master_trade_row(data, event_id)

        summary: Dict[str, Any] = {
            "event_id": event_id,
            "normalized_event": ev,
            "actions_created": [],
        }

        if ev == "OPEN":
            summary["actions_created"] = create_open_broadcast(data)
        elif ev == "MODIFY":
            summary["actions_created"] = create_modify_or_close_actions(data, "MODIFY")
        elif ev == "CLOSE":
            summary["actions_created"] = create_modify_or_close_actions(data, "CLOSE")
        else:
            logger.warning(
                "Master event not recognized for copier (expected OPEN/MODIFY/CLOSE) | raw=%r",
                data.get("event"),
            )

        n = len(summary["actions_created"])
        logger.info(
            "Broadcast engine | event_id=%s normalized=%s actions_queued=%s ids=%s",
            event_id,
            ev or "(none)",
            n,
            summary["actions_created"] if n <= 20 else f"{n} ids",
        )

        return summary

    return storage.with_csv_lock(_run)


# --- client poll ---


def get_oldest_pending_action_for_client(client_account_login: str) -> Optional[Dict[str, str]]:
    login = str(client_account_login).strip()
    rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    pending = [r for r in rows if r["client_account_login"] == login and r["status"] == STATUS_PENDING]
    if not pending:
        return None
    pending.sort(key=lambda r: r.get("created_at_utc", ""))
    return pending[0]


def poll_next_action_for_client(client_account_login: str) -> Optional[Dict[str, str]]:
    """
    Return oldest pending action and set sent_at_utc once (still PENDING until confirm).
    """

    def _run() -> Optional[Dict[str, str]]:
        row = get_oldest_pending_action_for_client(client_account_login)
        if row:
            storage.update_action_sent_at(row["action_id"], row["client_account_login"])
            logger.info(
                "Client poll | account=%s delivered action_id=%s type=%s master_ticket=%s",
                str(client_account_login).strip(),
                row.get("action_id"),
                row.get("action_type"),
                row.get("master_ticket"),
            )
        else:
            logger.debug(
                "Client poll | account=%s no pending action",
                str(client_account_login).strip(),
            )
        return row

    return storage.with_csv_lock(_run)


def action_to_poll_json(row: Dict[str, str]) -> Dict[str, Any]:
    mt = row["master_ticket"].strip()
    try:
        master_ticket_out: Any = int(mt) if mt.isdigit() else mt
    except ValueError:
        master_ticket_out = mt
    ctk = (row.get("client_ticket") or "").strip()
    try:
        client_ticket_out: Any = int(ctk) if ctk.isdigit() else (ctk or "")
    except ValueError:
        client_ticket_out = ctk or ""

    return {
        "action_id": row["action_id"],
        "action_type": row["action_type"],
        "master_ticket": master_ticket_out,
        "symbol": row["symbol"],
        "position_type": row["position_type"],
        "volume": _maybe_float_str(row["volume"]),
        "open_price": _maybe_float_str(row["open_price"]),
        "sl": _maybe_float_str(row["sl"]),
        "tp": _maybe_float_str(row["tp"]),
        "magic": _maybe_int_str(row["magic"]),
        "comment": row.get("comment", ""),
        "client_ticket": client_ticket_out,
    }


def _maybe_float_str(s: str) -> Any:
    t = (s or "").strip()
    if t == "":
        return 0.0
    try:
        return float(t)
    except ValueError:
        return t


def _maybe_int_str(s: str) -> Any:
    t = (s or "").strip()
    if t == "":
        return 0
    try:
        return int(float(t))
    except ValueError:
        return t


# --- confirm ---


def confirm_client_action(payload: Dict[str, Any]) -> Tuple[bool, str]:
    def _run() -> Tuple[bool, str]:
        action_id = str(payload.get("action_id", "")).strip()
        login = str(payload.get("client_account_login", "")).strip()
        status = str(payload.get("status", "")).strip().upper()
        msg = str(payload.get("message", "")).strip()
        ctk_raw = payload.get("client_ticket", 0)
        client_ticket = str(ctk_raw).strip() if ctk_raw is not None else ""

        if not action_id or not login:
            return False, "action_id and client_account_login are required"
        if status not in ("SUCCESS", "FAILED"):
            return False, "status must be SUCCESS or FAILED"

        rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
        target: Optional[Dict[str, str]] = None
        for r in rows:
            if r["action_id"] == action_id and r["client_account_login"] == login:
                target = r
                break
        if not target:
            return False, "action not found for this client"

        if target["status"] != STATUS_PENDING:
            return False, "action is no longer pending"

        action_type = target["action_type"].strip().upper()
        master_ticket = target["master_ticket"].strip()

        existing_ctk = (target.get("client_ticket") or "").strip()
        if status == "SUCCESS":
            ctk_for_row = client_ticket if client_ticket and client_ticket != "0" else existing_ctk
        else:
            ctk_for_row = existing_ctk

        storage.update_action_status(
            action_id,
            login,
            status=status,
            client_ticket=ctk_for_row,
            message=msg,
            set_confirmed_now=True,
        )

        # On OPEN success, persist mapping (one row per master+client)
        map_ctk = client_ticket if client_ticket and client_ticket != "0" else existing_ctk
        if action_type == "OPEN" and status == STATUS_SUCCESS and map_ctk and map_ctk != "0":
            sym = target.get("symbol", "")
            pos = target.get("position_type", "")
            if not storage.ticket_map_exists(master_ticket, login):
                storage.append_ticket_map_row(master_ticket, login, map_ctk, sym, pos)
                logger.info(
                    "Ticket map created | master_ticket=%s client_account=%s client_ticket=%s symbol=%s",
                    master_ticket,
                    login,
                    map_ctk,
                    sym,
                )
            else:
                logger.info(
                    "Ticket map unchanged (already exists) | master_ticket=%s client_account=%s",
                    master_ticket,
                    login,
                )

        storage.append_action_log(action_id, login, status, msg)
        logger.info(
            "Client confirm | action_id=%s type=%s client=%s status=%s master_ticket=%s message=%r",
            action_id,
            action_type,
            login,
            status,
            master_ticket,
            (msg[:200] if msg else ""),
        )
        return True, "action confirmation stored"

    return storage.with_csv_lock(_run)


# --- dashboard / views ---


def count_open_mapped_trades() -> int:
    """
    Mappings from successful OPEN minus pairs that already have a SUCCESS CLOSE
    (same master_ticket + client_account_login).
    """
    maps = storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS)
    actions = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    closed_pairs: Set[Tuple[str, str]] = set()
    for a in actions:
        if a["action_type"].strip().upper() != "CLOSE":
            continue
        if a["status"] != STATUS_SUCCESS:
            continue
        closed_pairs.add((a["master_ticket"].strip(), a["client_account_login"].strip()))
    n = 0
    for m in maps:
        key = (m["master_ticket"].strip(), m["client_account_login"].strip())
        if key not in closed_pairs:
            n += 1
    return n


def dashboard_stats() -> Dict[str, int]:
    clients = get_all_clients()
    active = len(get_active_clients())
    trades = storage.read_csv_safe(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
    actions = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    pend = sum(1 for a in actions if a["status"] == STATUS_PENDING)
    ok = sum(1 for a in actions if a["status"] == STATUS_SUCCESS)
    fail = sum(1 for a in actions if a["status"] == STATUS_FAILED)
    maps = storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS)
    return {
        "total_clients": len(clients),
        "active_clients": active,
        "total_master_events": len(trades),
        "pending_actions": pend,
        "successful_actions": ok,
        "failed_actions": fail,
        "total_broadcasts": len(actions),
        "total_placements_success": ok,
        "total_placements_failed": fail,
        "open_mapped_trades": count_open_mapped_trades(),
        "total_mapped_trades": len(maps),
    }


def get_master_events_newest_first() -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
    rows.sort(key=lambda r: r.get("received_at_utc", ""), reverse=True)
    return rows


def filter_master_events_for_ui(
    rows: List[Dict[str, str]],
    *,
    symbol: str = "",
    event_type: str = "",
    master_ticket: str = "",
    search: str = "",
) -> List[Dict[str, str]]:
    """
    Filter master trade rows (already sorted newest-first). Case-insensitive contains on text fields.
    event_type: OPEN / MODIFY / CLOSE (normalized via normalize_master_event on stored event text).
    """
    sym_f = (symbol or "").strip().lower()
    ev_f = (event_type or "").strip().upper()
    mt_f = (master_ticket or "").strip()
    q = (search or "").strip().lower()

    def matches(r: Dict[str, str]) -> bool:
        if sym_f and sym_f not in (r.get("symbol") or "").lower():
            return False
        if ev_f:
            if normalize_master_event(r.get("event")) != ev_f:
                return False
        if mt_f and (r.get("master_ticket") or "").strip() != mt_f:
            return False
        if q:
            hay = " ".join(
                str(r.get(k) or "")
                for k in (
                    "event_id",
                    "event",
                    "master_ticket",
                    "symbol",
                    "position_type",
                    "master_account_login",
                    "master_account_name",
                    "volume",
                    "comment",
                )
            ).lower()
            if q not in hay:
                return False
        return True

    return [r for r in rows if matches(r)]


def action_summary_by_master_ticket() -> Dict[str, Dict[str, int]]:
    """Per master_ticket: counts of PENDING / SUCCESS / FAILED in action queue."""
    out: Dict[str, Dict[str, int]] = {}
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        mt = (r.get("master_ticket") or "").strip()
        if not mt:
            continue
        st = (r.get("status") or "").strip().upper()
        bucket = out.setdefault(mt, {"PENDING": 0, "SUCCESS": 0, "FAILED": 0, "OTHER": 0})
        if st in ("PENDING", "SUCCESS", "FAILED"):
            bucket[st] += 1
        else:
            bucket["OTHER"] += 1
    return out


def get_recent_master_events(limit: int = 10) -> List[Dict[str, str]]:
    rows = get_master_events_newest_first()
    return rows[: max(0, limit)]


def get_recent_actions(limit: int = 10) -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    rows.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)
    return rows[: max(0, limit)]


def distinct_clients_from_action_queue() -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        cl = (r.get("client_account_login") or "").strip()
        if cl and cl not in seen:
            seen.add(cl)
            out.append(cl)
    out.sort()
    return out


def get_actions_filtered(
    *,
    status_filter: Optional[str] = None,
    client_filter: str = "",
    action_type_filter: str = "",
) -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    rows.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)
    cf = (client_filter or "").strip()
    atf = (action_type_filter or "").strip().upper()
    if status_filter and status_filter.upper() not in ("", "ALL"):
        f = status_filter.upper()
        rows = [r for r in rows if (r.get("status") or "").strip().upper() == f]
    if cf:
        rows = [r for r in rows if (r.get("client_account_login") or "").strip() == cf]
    if atf:
        rows = [r for r in rows if (r.get("action_type") or "").strip().upper() == atf]
    return rows


def get_actions_newest_first(status_filter: Optional[str] = None) -> List[Dict[str, str]]:
    return get_actions_filtered(status_filter=status_filter)


def get_ticket_mappings_newest_first() -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS)
    rows.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)
    return rows


def _rollup_client_for_master_ticket(
    client_login: str,
    actions: List[Dict[str, str]],
    map_by_client: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    """Build one dashboard row: placement outcome, ticket, pending/success/fail counts."""
    mapped = map_by_client.get(client_login, {})
    mapped_ticket = (mapped.get("client_ticket") or "").strip()

    mine = [a for a in actions if a["client_account_login"] == client_login]
    if not mine:
        if mapped_ticket:
            return {
                "client_account_login": client_login,
                "broadcasted": False,
                "placement_state": "MAPPED",
                "placement_label": "Mapped only (no queue rows for this ticket)",
                "mapped_client_ticket": mapped_ticket,
                "confirmed_client_ticket": "",
                "display_client_ticket": mapped_ticket,
                "pending_count": 0,
                "success_count": 0,
                "failed_count": 0,
                "last_action_id": "",
                "last_action_type": "",
                "last_status": "",
                "latest_action_status": "",
                "last_message": "",
            }
        return {
            "client_account_login": client_login,
            "broadcasted": False,
            "placement_state": "NONE",
            "placement_label": "Not broadcast",
            "mapped_client_ticket": "",
            "confirmed_client_ticket": "",
            "display_client_ticket": "—",
            "pending_count": 0,
            "success_count": 0,
            "failed_count": 0,
            "last_action_id": "",
            "last_action_type": "",
            "last_status": "",
            "latest_action_status": "",
            "last_message": "",
        }

    opens = [a for a in mine if a["action_type"].strip().upper() == "OPEN"]

    open_success = None
    for a in reversed(sorted(opens, key=lambda x: x.get("created_at_utc", ""))):
        if a["status"] == STATUS_SUCCESS:
            open_success = a
            break
    open_pending = any(a["status"] == STATUS_PENDING for a in opens)
    open_failed_any = any(a["status"] == STATUS_FAILED for a in opens)
    ticket_from_open = (open_success.get("client_ticket", "") if open_success else "").strip()

    if open_success:
        placement_state = "SUCCESS"
        placement_label = "Placed successfully"
        display_ticket = ticket_from_open or mapped_ticket
    elif open_pending:
        placement_state = "PENDING"
        placement_label = "OPEN pending (not confirmed yet)"
        display_ticket = mapped_ticket or "—"
    elif open_failed_any and not open_success:
        placement_state = "FAILED"
        placement_label = "OPEN failed (see actions log)"
        display_ticket = "—"
    else:
        placement_state = "OTHER"
        placement_label = "No OPEN row (MODIFY/CLOSE only)"
        display_ticket = mapped_ticket or "—"

    pend_n = sum(1 for a in mine if a["status"] == STATUS_PENDING)
    ok_n = sum(1 for a in mine if a["status"] == STATUS_SUCCESS)
    fail_n = sum(1 for a in mine if a["status"] == STATUS_FAILED)

    last = sorted(mine, key=lambda x: x.get("created_at_utc", ""))[-1] if mine else None

    last_st = last.get("status", "") if last else ""
    return {
        "client_account_login": client_login,
        "broadcasted": len(mine) > 0,
        "placement_state": placement_state,
        "placement_label": placement_label,
        "mapped_client_ticket": mapped_ticket,
        "confirmed_client_ticket": ticket_from_open,
        "display_client_ticket": display_ticket if display_ticket else "—",
        "pending_count": pend_n,
        "success_count": ok_n,
        "failed_count": fail_n,
        "last_action_id": last.get("action_id", "") if last else "",
        "last_action_type": last.get("action_type", "") if last else "",
        "last_status": last_st,
        "latest_action_status": last_st,
        "last_message": (last.get("message", "")[:120] if last else ""),
    }


def build_master_ticket_detail(master_ticket: str) -> Dict[str, Any]:
    mt = str(master_ticket).strip()
    master_rows = [
        r
        for r in storage.read_csv_safe(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
        if r["master_ticket"] == mt
    ]
    master_rows.sort(key=lambda r: r.get("received_at_utc", ""), reverse=True)

    actions = [r for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS) if r["master_ticket"] == mt]
    actions.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)

    mappings = get_ticket_mappings_for_master_ticket(mt)
    map_by_client = {m["client_account_login"]: dict(m) for m in mappings}

    client_logins = set()
    for a in actions:
        client_logins.add(a["client_account_login"])
    for m in mappings:
        client_logins.add(m["client_account_login"])

    per_client = [
        _rollup_client_for_master_ticket(cl, actions, map_by_client)
        for cl in sorted(client_logins)
    ]

    latest_master = master_rows[0] if master_rows else None
    master_chrono = sorted(master_rows, key=lambda r: r.get("received_at_utc", ""))

    return {
        "master_ticket": mt,
        "latest_master_event": latest_master,
        "master_events": master_chrono,
        "master_events_newest_first": master_rows,
        "actions": actions,
        "mappings": mappings,
        "per_client": per_client,
    }
